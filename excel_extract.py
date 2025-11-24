import openai
from fastapi import HTTPException
from BOM_utils import safe_json_loads, clean_component_name, safe_float
import json
import os
from dotenv import load_dotenv
import pandas as pd

# Logger integration
from logger import setup_logger
logger = setup_logger("excel_matching")

# Load environment variables from .env file
load_dotenv()

# Get API key from env
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")


def excel_product_weight_extractor(excel_text: str):
    """
    LLM se Excel text me se 'product/garment/total/net weight' dhoondhkar
    value ko kilograms me normalize karke laata hai.
    Return: float (kg) | None
    """
    if not OPENAI_API_KEY or not excel_text or not excel_text.strip():
        logger.warning("API key missing or empty excel_text in excel_product_weight_extractor")
        return None

    prompt = f"""
You will read a plain-text dump of an Excel sheet related to a garment/BOM.

Goal: Extract a SINGLE **product-level** mass (not per-component) and return it in **kilogram(s)** as a number.

How to choose the row:
- Prefer labels (case-insensitive) in this order: "Product Weight" > "Garment Weight" > "Total Weight" > "Net Weight" > generic "Weight".
- Ignore rows that are clearly about components/parts or per-piece hardware (buttons, snaps, zippers) or fabrics/GSM.
- If multiple candidates exist, pick the one most clearly referring to the whole product.

Allowed mass units and conversions:
- kg(s) → value
- g(s) / gram(s) / grams(s) → value / 1000
- mg(s) / milligram(s) / milligrams(s) → value / 1,000,000
- lb(s) / pound(s) / pounds(s) → value × 0.45359237
- oz(s) / ounce(s) / ounces(s) → value × 0.028349523125
If no unit is written but the row label explicitly says weight (product/garment/total/net), assume gram(s).

Strictly DO NOT treat these as mass weights: GSM, g/m², gm/m2, tex, denier, length/area units (cm, in, yd, m, m²), or counts (ea, set).

Output:
Return ONLY a valid JSON object with this exact shape:
{{ "product_weight_kg": <number or null> }}

Examples:
- "Product Weight: 300 g(s)"  → {{ "product_weight_kg": 0.3 }}
- "Garment Weight 0.25 kg(s)" → {{ "product_weight_kg": 0.25 }}
- "Total Weight: 1.2lb(s)"    → {{ "product_weight_kg": 0.5443 }}
- "Weight: 88.5" (label says weight, no unit) → gram(s) assumed → {{ "product_weight_kg": 0.0885 }}
- If nothing reliable → {{ "product_weight_kg": null }}

Excel Text:
---------------------------
{excel_text}
---------------------------
Return only the JSON.
    """
    try:
        resp = openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=300,
            temperature=0
        )
        out = resp.choices[0].message["content"].strip()
        data = safe_json_loads(out)
        if isinstance(data, dict):
            val = data.get("product_weight_kg", None)
            if isinstance(val, (int, float)):
                logger.info(f"Extracted product_weight_kg: {val}")
                return float(val)
    except Exception as e:
        logger.error(f"Error in excel_product_weight_extractor: {e}")
    return None


def excel_matching_extractor(pdf_components, excel_text, product_info=None):
    """
    Uses prompt to match PDF extracted components with Excel data to assign weights.
    Output is JSON mapping: Original_Component_Name -> weight(float) or "To Be Reviewed".
    Attempts product-level weight extraction if product_info given.
    """
    if not OPENAI_API_KEY:
        logger.warning("Missing OpenAI API key, cannot perform excel_matching_extractor.")
        return {
            "product_weight": None,
            **{comp.get("Component_name", f"Unknown_{i}"): "To Be Reviewed"
               for i, comp in enumerate(pdf_components)}
        }

    components_for_prompt = []
    for comp in pdf_components:
        original_name = comp.get("Component_name", "")
        cleaned_name = clean_component_name(original_name)
        components_for_prompt.append({
            "Original_Component_Name": original_name,
            "Cleaned_Component_Name": cleaned_name,
            "Component_type": comp.get("Component_type"),
            "Component_composition": comp.get("Component_composition")
        })

    product_prompt_block = ""
    if product_info:
        product_name = product_info.get("Product Name") or product_info.get("raw_product_name") or ""
        product_composition = product_info.get("Material") or product_info.get("raw_material") or ""
        product_prompt_block = f"""
**Product Info (try to match product-level weight as well):**
- Product Name: {product_name}
- Product Composition: {product_composition}
"""

    prompt = f"""You are an expert data extraction and matching assistant. Your task is to accurately match PDF-extracted components and the product itself to their corresponding weights found in the provided Excel data snippet.



### **Provided Inputs:**

1.  **PDF Components** (JSON format):

    * Each component includes `Original_Component_Name`, `Cleaned_Component_Name`, `Component_type`, and `Component_composition`.

    * The final output JSON must use `Original_Component_Name` as the key.



2.  **Product Info** (if present):

    * Product Name and Product Composition are provided. Attempt to find a product-level weight in the Excel data (e.g., "Product Weight", "Garment Weight", "Total Weight", "Net Weight").

    * If found, return it as a separate key `"product_weight"` in the output JSON (as a float in kg, or null if not found).



3.  **Excel Data Snippet** (plain text):

    * Contains rows of data, typically with component descriptions and weights. Assume weight is usually the last numeric value in a relevant row.



### **Detailed Matching and Weight Assignment Strategy:**



1.  **Product Weight Extraction:**

    * Search for a single product-level weight in the Excel data, using labels like "Product Weight", "Garment Weight", "Total Weight", "Net Weight" (case-insensitive).

    * Ignore rows about components/parts or per-piece hardware (buttons, snaps, zippers) or fabrics/GSM.

    * If found, extract and convert to kilograms as per the rules below. If not found, set `"product_weight": null`.



2.  **Component Matching using Name:**

    * For each PDF component, primarily use its `Cleaned_Component_Name` to find potential matching descriptions within the `Excel Data Snippet`.

    * Use `Component_type` and `Component_composition` for context if needed.



3.  **Weight Extraction and Normalization (to kg):**

    • From the best-matched row, identify the weight value. It is usually the rightmost numeric token in that row or in the column clearly labeled for weight.

    • Parse the numeric value and its unit (if present). Support these units and convert to kilograms:

        - kg → value

        - g / gram / grams → value / 1000

        - mg / milligram / milligrams → value / 1,000,000

        - lb / lbs / pound / pounds → value × 0.45359237

        - oz / ounce / ounces → value × 0.028349523125

    • If no unit is present but the context clearly indicates a weight, assume grams and convert to kg (e.g., 88.5 → 0.0885).

    • Do NOT treat percentages (%) or non-mass units as weight (e.g., GSM/g/m², tex, denier, cm/in/yd/m/m², ea/set).

    • Return the final weight as a numeric float in kilograms (no unit string).

    • **Additionally, for each assigned weight, also return the unit as "kg(s)" (the string, exactly as shown).**

    • If the value is missing, ambiguous, or cannot be confidently parsed, return the exact string "To Be Reviewed" for both weight and unit.



4.  **Handling Non-Matches or Unparseable Weights:**

    * If, after diligently applying the above strategy (considering name, type, and composition), no sufficiently confident and consistent match can be found in the `Excel Data Snippet` for a PDF component: Assign the exact string **"To Be Reviewed"** for both weight and unit.

    * If a matching Excel row is identified, but the weight value in that row is missing, ambiguous, not clearly numeric (e.g., "N/A", "tbd"), or cannot be reliably parsed into a number: Assign the exact string **"To Be Reviewed"** for both weight and unit.

    * **Crucially: Do not guess or force a match if confidence is low.** It is much better to mark an item for manual review ("To Be Reviewed") than to assign an incorrect weight.



### **Output Format:**

* Return **only** a valid JSON object.

* The JSON object must include:

    * `"product_weight"`: The extracted product-level weight in kg (float), or null if not found.

    * For each `Original_Component_Name` from the input PDF component list, an object with:

        * `weight`: Its extracted numeric weight (as a float/number, e.g., `15.5`, `120.0`), or the exact string `"To Be Reviewed"`.

        * `unit`: The string `"kg(s)"` if a weight is assigned, or `"To Be Reviewed"` if not.

* Example Output:

    ```json

    {{

      "product_weight": 0.25,

      "100% Nylon (Recycled) Taffeta Piece Dyed": {{ "weight": 15.5, "unit": "kg(s)" }},

      "100% Polyester (Recycled) Warp Knit Brushed Piece Dyed": {{ "weight": "To Be Reviewed", "unit": "To Be Reviewed" }}

    }}

    ```



### **Input Data:**



**PDF Components (with `Cleaned_Component_Name` for matching and context):**

{json.dumps(components_for_prompt, indent=2)}

{product_prompt_block}

**Excel Data Snippet (search for matches and weights here):**

---------------------------

{excel_text}

---------------------------



Return **only** the JSON mapping.


"""

    try:
        response = openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=1800,
            temperature=0.0
        )
        output_text = response.choices[0].message["content"].strip()
        logger.debug(f"Excel matching LLM output: {output_text[:200]}...")

        if not (output_text.startswith('{') and output_text.endswith('}')):
            logger.warning("LLM output not a JSON object")
            mapping = None
        else:
            mapping = safe_json_loads(output_text)

        if mapping is None or not isinstance(mapping, dict):
            logger.warning("Excel matching output is invalid or None")
            return {
                "product_weight": None,
                **{comp.get("Component_name", f"Unknown_{i}"): "To Be Reviewed"
                   for i, comp in enumerate(pdf_components)}
            }
        product_weight = mapping.get("product_weight", None)
        final_mapping = {"product_weight": product_weight}
        all_original_names = {comp.get("Component_name") for comp in pdf_components if comp.get("Component_name")}

        for name in all_original_names:
            if name in mapping:
                value = mapping[name]
                if isinstance(value, dict) and "weight" in value:
                    w = value["weight"]
                    if isinstance(w, (int, float)):
                        safe_value = safe_float(w)
                        final_mapping[name] = safe_value if safe_value is not None else "To Be Reviewed"
                    elif w == "To Be Reviewed":
                        final_mapping[name] = "To Be Reviewed"
                    else:
                        final_mapping[name] = "To Be Reviewed"
                elif value == "To Be Reviewed":
                    final_mapping[name] = "To Be Reviewed"
                else:
                    final_mapping[name] = "To Be Reviewed"
            else:
                final_mapping[name] = "To Be Reviewed"

        # Add any missing original names to "To Be Reviewed"
        for comp_data in components_for_prompt:
            original_name = comp_data["Original_Component_Name"]
            if original_name and original_name not in final_mapping:
                final_mapping[original_name] = "To Be Reviewed"

        return final_mapping

    except openai.error.OpenAIError as e:
        logger.error(f"OpenAI API error in excel_matching_extractor: {e}")
        raise HTTPException(status_code=500, detail=f"OpenAI API error during Excel matching: {e}")

    except Exception as e:
        logger.error(f"Error in excel_matching_extractor: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Error in Excel matching extraction: {e}")


def process_excel_file(excel_file_path, usecols=None):
    try:
        cols = [1, 2, 3] if usecols is None else usecols
        df = pd.read_excel(excel_file_path, sheet_name=0, header=None, usecols=cols)
        excel_text = df.fillna('').astype(str).to_string(index=False, header=False)
        logger.info(f"Extracted text from Excel file {excel_file_path}")
        return excel_text, df
    except ValueError as e:
        logger.warning(f"Requested columns missing in Excel, loading full sheet: {e}")
        df = pd.read_excel(excel_file_path, sheet_name=0, header=None)
        excel_text = df.fillna('').astype(str).to_string(index=False, header=False)
        return excel_text, df
    except Exception as e:
        logger.error(f"Error processing Excel file {excel_file_path}: {e}")
        raise
