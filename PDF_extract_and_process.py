import openai
import os
from fastapi import HTTPException
from BOM_utils import safe_json_loads, process_product_data, remove_product_component, extract_pages_from_pdf, chunk_text
from dotenv import load_dotenv

# Load environment variables from a .env file
load_dotenv()

# Get the API key from the environment
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

def extract_raw_data(pdf_text):
    """
    Extract RAW product and component information directly from PDF text without any processing.
    Returns exact text as found in the PDF.
    """
    if not OPENAI_API_KEY:
        raise HTTPException(status_code=500, detail="OpenAI API Key not configured. Cannot extract raw data.")

    prompt = f"""
Extract the RAW product and component information from the PDF text below. Output a JSON object with exactly two keys: "product" and "components".

CRITICAL: Extract EXACT text as it appears in the PDF. Do NOT process, clean, standardize, or modify any text. Return the literal strings as found in the document.

The "product" key must contain an object with these keys (extract exact text only):
- "name": Exact product name as written in PDF
- "product_type": Exact variation text as found
- "code": Exact code including any letters/symbols  
- "category": Exact category text as written
- "sub_category": Exact product type text
- "style": Exact style description but it should be under limited styles that you might recognize and people generally use 
- "sku": Exact SKU/stock code as written
- "weight": Exact weight text including units
- "uom": Exact unit text as written
- "variation_attribute_size": Exact size text as found
- "variation_attribute_colour": Exact color text as found
- "attr_category": Exact department/category text
- "assembly_supplier": Complete supplier text as found (full text including contact details). Leave blank if no related info found.
- "material": Exact material text as written  Leave blank if no related info found.
- "year": Exact year text as written. Make sure to include all relevant details. Leave blank if no related info found.
- "season": Exact season text as written. Make sure to include all relevant details. Leave blank if no related info found.
- "description": Exact description text as written Leave blank if no related info found.

RAW WEIGHT RULE:
- Do NOT convert or standardize any weights in RAW output.
- Keep the original string (e.g., "88.5 g", "0.3 kg"). Do not infer or change units.

PRIMARY COMPONENT — DETECTION, UNIQUENESS & VALID VALUES (CRITICAL):
- Any component type can be primary (fabric, fill, interlining, trim, etc.).
- Mark a component as primary only when there is an explicit primary indicator in the BOM. Accept these (case-insensitive), in priority order:
  1) Section/table headers containing the word “Primary” (e.g., "Primary Fabric", "Primary Component", "Primary Fill", "Primary Shell").
  2) Row-level labels/flags next to a component such as "(Primary)", "Primary", "[Primary]", "Primary: <component>", "Primary? Yes/True", "Primary = Yes/True".
  3) A named field like "Primary Component:" followed by the component's value.
- If multiple items are explicitly flagged primary, select the first in document order and set all others to "is_primary": false.
- If no explicit primary signal exists anywhere, set every component’s "is_primary" to false. Do not infer primary from percentage, GSM, supplier, ordering, or generic words like "main/self/shell/body" unless they are part of an explicit primary label as defined above.
- "is_primary": Boolean per the PRIMARY rules above (true/false only; never null)

The "components" key must contain an array of objects. Each object must have:
- "code": Exact component code as written (may include letters/symbols)
- "name": Exact component text including any supplier names/details.
- "type": Exact type description as found
- "composition": Exact composition text as written
- "supplier": Complete supplier text as found in PDF
- "weight": Exact weight text including units if present; otherwise null. Do NOT convert units in RAW.
- "is_primary": Boolean per STRICT PRIMARY RULE above (true/false only; never null)

Example of RAW extraction:
    "code": "Item#100149127/B"
    "name": "100% Nylon (Recycled) Taffeta Piece Dyed - GSI GREOS CORPORATION Takahisa Okamura"
    "type": "Fabric Material/Textile"
Ensure that the components extracted are proper and as per the pdf. 
PDF Text:
---------------------------
{pdf_text}
---------------------------
Output only valid JSON.
    """

    try:
        response = openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000,
            temperature=0
        )
        output_text = response.choices[0].message["content"].strip()
        result = safe_json_loads(output_text)

        if result is None or not isinstance(result, dict) or "product" not in result or "components" not in result:
            return {"product": {}, "components": []}

        return result
    except Exception as e:
        print(f"Error in raw data extraction: {e}")
        return {"product": {}, "components": []}

def extract_processed_data(pdf_text):
    """
    Extract PROCESSED product and component information with standardization and formatting.
    """
    if not OPENAI_API_KEY:
        raise HTTPException(status_code=500, detail="OpenAI API Key not configured. Cannot extract processed data.")

    prompt = f"""
Extract and PROCESS product and component information from the PDF text below. Output a JSON object with exactly two keys: "product" and "components".
 
Apply standardization and formatting to create clean, consistent data suitable for e-commerce systems.
 
The "product" key must contain an object with these PROCESSED fields:
- "Product Name": Clean, formatted product name
- "product_type": 'variant' if size/color variations exist, otherwise 'Single'
- "code": Numeric-only product code (remove letters/symbols)
- "category": Must be "apparels" or "bag" only
- "sub_category": Select the CLOSEST MATCH from this exact list: Apron,Shirts, Baby Socks, Back packs, Bag (Cotton Bag), Barrel bag, Bathrobes, Beanie, Bedlinen, Blankets, Blouse, Board Shorts, Bodysuit, Boys Crew neck, Boys Racer, Bra, Bra - Padded, Bucket Hat, Casual bottom, Coats, Cooler bag, Covers, Crewneck Full sleeve, Crewneck Half sleeve, Cross body bags, Culottes, Curtains, Denim Jean, Dresses, Duffle Bag, Dungarees, Duvets, Fabric, Fiber, Fitted sheet, Fleece, Fleece Pullover, Full-Zip Fleece, Girls Crew neck, Gloves, Gymsac, Handbags, Headbands, Headwear (Cap), Holdall Bag, Hoodies, Interlinning, Jackets, Jammer, Joggers, Jumpsuit, Knitwear, Leather Bag, Leggings, Maxi, Men's Racer, Moulded hat, Neck warmer, Onesies, Others, Pants, Picnic Blanket, Playsuit, Pot Holder, Pouch bag, Racerback Tank, Rollers, Roman Blinds, Rompasuit, Rompers, Scarf, School/Book Bag, Shirts, Shorts, Shoulder bag, Shower Curtains, Skirt, Sleep set, Sleepsack, Socks, Sports Bra, Sports Shoes, Sports Socks, Stuff bag, Suitcase, Surfsuit - Girls, Surfsuit - Women, Sweaters, Sweatpants, Sweatshirt, Sweatskirt, Swimming Pants, Swimming Suit, T-Shirt, Table Linen, Tights, Tote Bag, Towels, Trench Coat, Trousers-Knitted, Trousers-Woven, Tunic, Underwear, Utility bags, Vest, Wallet, Washed Cotton (knit), Winter boots, Womens Top, Yarn, Zebra Blinds
- "style": Select the CLOSEST MATCH from this exact list: Long sleeve T-shirts, Polo T-shirts, Tank top, V neck, Crew neck, Henley, Scoop neck, Cap sleeve, Singlet, Yoke, High neck t-shirts, Camo, Disco, stirrup, Abstract printed leggings, Jeggings, Wet Leather, Ombre(gym) leggings, Sheer Contour, Churidar Fit, Soccer mom shirt, CARGO SHORTS, TENNIS SHORTS, Flat Front, Denim, Swimming, G-String, Boyshort, Bikini, Hipster, Thong, Boxer, Trunks, Boxer Brief, Jamaican shorts, Gym shorts, Compression shorts, Cut off shorts, Capri, Baggy shorts, Bermuda shorts, Boyfriend shorts, Boy shorts, Booty shorts, Bermuda, PLEATED SHORTS, LINEN SHORTS, Cardigan Sweaters, Pullover Sweaters, Princess vest, Other, V-neck shirt, western shirt, Raglan Sleeved Comfy Pajama, Striped Two-Piece Pajama, Collared Neck Silk Pajama, Jersey Fabricated Plain Pajama, Cuffed Short Sleeved Pajamas, Cotton Printed Pajama, Satin Pajamas, Silk Pajamas, Linen Pajamas, Flannel Pajamas, Fleece Pajamas, Seamless Cotton & Lace, Control Brief, High-Cut / French-Cut, Tanga Brief, Brief, Other, Other, Other, Running, Cargo Pants, Briefs, Cotton Pajamas, Chinos, Strait, Slim, Skinny, Tapered jeans, Bootcut jeans, Flannel Shirt, OVERSHIRT, CUBAN COLLAR SHIRT, Oxford Button-Down Shirt, Boho-chic printed crop shirt, Frill shirt, Hawaiian collar satin shirt, Casual striped shirt, Check shirt, Formal shirt, Crewneck Sweater, V-Neck Sweater, Flare jeans, Low rise jeans, High-waist jeans, Capri jeans, Ripped jeans, Skinny jeans, Boyfriend jeans, Straight or cigarette jeans, Printed Rompers, Denim Rompers, Zipped Rompers, Sleeveless Romper, Wide-Legged Romper, Crochet Romper, Striped Romper, Thigh Mesh Gym Jogger, Cargo Black Cotton Jogger, Relaxed Joggers, Athletic Fit Joggers, French Terry Tapered Cuff Logo, Regular Fit Lounge, Zipper Hoodies, Pullover Hoodie, Fur Hoodies, Sportswear Hoodie, Other, Slim Fit Hoodies, Polo Hoodies, Color block Hoodies, Wind-breakers, Topcoat, Peacoat, Bomber Jacket, Down Jacket, Moto Jacket, Parka, Slim Fit Suit, Classic Fit Suit, Modern Fit Suit, Notch Lapel, Shawl Lapel, Peak Lapel, Single Vent Suit, Double Vent, No Vent, Tunic Sweaters, Turtleneck Sweaters, Mock Turtleneck Sweater, Sleeveless sleep sacks, Swaddle-style sleep sacks, Weighted sleep sacks, Ankle Length Socks, Quarter Length Socks, Crew Length Socks, Mid-Calf Length Socks, Calf Length Socks, Knee Length Socks, Thigh High Socks, Slip-On Paddings, Swim dress, swim trunk, Bandeaukini, Fringe Bikini, Flounce Bikini, String Bikini, Microkini, Tankini, Trikini, Sling Bikini, Skirtini, High-Waisted Bikini, Other, Terry Bella Shorts, Pactimo Alpine Thermal, Nylon Board Shorts, Apex Trunks, Prana Fenton Boardshort, Patagonia Wavefarer Boardshorts, Arch Boardshorts, Compression sports bra, Encapsulation Sports Bra, Criss-Cross Back, Racerback Bra, Pullover Bra, Back Closure Bra, Half slip on, Invisible, Ankle socks, Quarter socks, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Other, Single, Baselayer Top, Base Layer Bottom, Seamless, Seamless, Seamless, Seamless, Seamless)
- "sku": Alphanumeric SKU only
- "weight": Numeric value as string
- "uom": Standardized unit: kg(s), gram(s), or milligram(s)
- "variation_attribute_size": Size range in XS-4XL format  Leave blank if no related info found.
- "variation_attribute_colour": Colors in title case, comma-separated Leave blank if no related info found.
- "attr_category": Department (Men, Women, Kids, Unisex) Leave blank if no related info found.
- "assembly_supplier": Supplier name only (no contact details) Leave blank if no related info found.
- "Material": Clean material composition Leave blank if no related info found.
- "year": The year as a four-digit number  Leave blank if no related info found.
- "season": Seasons like fall, spring, summer, winter, summer-fall, etc. Only a valid season name should be used. Leave blank if no related info found.
- "description": Exact description text as written Leave blank if no related info found.
 
IMPORTANT: For "sub_category" and "style", you MUST choose the closest match from the lists above. Do not invent new values. If nothing is close, use "Others" for sub_category and "Other" for style.

UNIT STANDARDIZATION (CRITICAL):
- For any mass/weight values, return **kilograms (kg)** as a numeric float (no unit string in the value).
- For components, the field name must be **"Component Weight"** and the value must be a number in kg (e.g., 0.0885).
- If the source shows grams/mg/lb/oz, convert to kg.
- If no unit is shown but the context clearly indicates weight, assume grams and convert to kg (e.g., 88.5 → 0.0885). 

PRIMARY COMPONENT — DETECTION, UNIQUENESS & VALID VALUES (CRITICAL):
- Any component type can be primary (fabric, fill, interlining, trim, etc.).
- Mark a component as primary only if there is an explicit primary indicator in the BOM (same acceptance rules as above): section/table headers with “Primary”; row-level flags like "(Primary)", "Primary? Yes/True", "Primary = Yes/True"; or a named field like "Primary Component:".
- If multiple components are explicitly marked primary, keep only the first (document order) as "is_primary": true; set all others to false.
- If there is no explicit primary signal, all components must have "is_primary": false.
- There must be at most one "is_primary": true in the entire output. Prefer exactly one when an explicit signal exists.
- "is_primary" must always be a JSON boolean true/false (never null, strings, or numbers).
 
The "components" key must contain an array of objects. Each object must have:
- "Component_code": Numeric code only (minimum 8 digits)
- "Component_name": Clean component description (remove supplier names/contacts)
- "Component_type": Alphabetical category only
- "Component_composition": Percentages and material names only
- "Component_supplier": Complete formatted address/contact details only for that component. Two components might or might not have same supplier.
- "Component Weight": Numeric weight value in kg. Extract the exact weight from the PDF for this specific component (ensure 1-to-1 matching between component name and its weight value)
- "is_primary": Boolean per the PRIMARY rules above (true/false only; never null)

COMPONENT WEIGHT EXTRACTION - CRITICAL RULES FOR ACCURACY:
- When extracting component weights, carefully examine the BOM line-by-line to match each component with its corresponding weight.
- IMPORTANT: Do NOT shift weights down rows - ensure Component A's weight is matched to Component A, not to Component B.
- Extract weight in the same row/section as the component name. If weight appears in a separate column on the same line, use that value.
- If a component spans multiple lines (e.g., "100% Nylon Taffeta" on line 1, "0.5kg" on line 2), check if they are logically part of the same entry.
- For each component object, verify: Component_code, Component_name, and Component Weight are in the SAME row context.
 
Example of PROCESSED extraction with correct weight alignment:
    Line 1: Code: 100149127, Name: "100% Nylon (Recycled) Taffeta", Type: "Fabric", Weight: 0.037 kg
    Line 2: Code: 100149128, Name: "Interlining", Type: "Interlining", Weight: 0.005 kg
    (Correctly mapped - NOT shifting weights between rows)

Output:
    "Component_code": "100149127"
    "Component_name": "100% Nylon (Recycled) Taffeta"
    "Component_type": "Fabric"
    "Component_weight": 0.037
    "is_primary": true
    
    "Component_code": "100149128"
    "Component_name": "Interlining"
    "Component_type": "Interlining"
    "Component_weight": 0.005
    "is_primary": false
 
PDF Text:
---------------------------
{pdf_text}
---------------------------
Output only valid JSON.
    """

    try:
        response = openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000,
            temperature=0
        )
        output_text = response.choices[0].message["content"].strip()
        result = safe_json_loads(output_text)

        if result is None or not isinstance(result, dict) or "product" not in result or "components" not in result:
            return {"product": {}, "components": []}

        return result
    except Exception as e:
        print(f"Error in processed data extraction: {e}")
        return {"product": {}, "components": []}

def classify_pdf_data(pdf_text):
    """
    Extract product and component information using two separate OpenAI calls.
    First call extracts raw data, second call extracts processed data.
    Combines both into a unified structure.
    """
    # Define keys for default structure
    product_keys = [
        "Product Name", "product_type", "code", "category", "sub_category", "style",
        "sku", "weight", "uom", "variation_attribute_size", "variation_attribute_colour",
        "attr_category", "assembly_supplier", "Material", "year", "season", "description"
    ]
    product_raw_keys = [
        "raw_product_name", "raw_product_type", "raw_code", "raw_category", "raw_sub_category", "raw_style",
        "raw_sku", "raw_weight", "raw_uom", "raw_variation_attribute_size", "raw_variation_attribute_colour",
        "raw_attr_category", "raw_assembly_supplier", "raw_material", "raw_year", "raw_season", "raw_description"
    ]
    component_keys = [
        "Component_code", "Component_name", "Component_type", "Component_composition",
        "Component_supplier", "Component Weight", "is_primary"
    ]
    component_raw_keys = [
        "raw_component_code", "raw_component_name", "raw_component_type", "raw_component_composition",
        "raw_component_supplier", "raw_component_weight", "is_primary"
    ]
    
    # Create default structures
    default_product = {k: None for k in product_keys}
    default_product.update({k: None for k in product_raw_keys})
    default_result = {"product": default_product, "components": []}

    if not OPENAI_API_KEY:
        raise HTTPException(status_code=500, detail="OpenAI API Key not configured. Cannot classify PDF data.")

    print(f"DEBUG: Starting dual extraction for PDF text (length: {len(pdf_text)})")
    
    # Step 1: Extract RAW data
    print("DEBUG: Extracting RAW data...")
    raw_result = extract_raw_data(pdf_text)
    raw_product = raw_result.get("product", {})
    raw_components = raw_result.get("components", [])
    print(f"DEBUG: Raw extraction completed. Product fields: {len(raw_product)}, Components: {len(raw_components)}")
    
    # Step 2: Extract PROCESSED data
    print("DEBUG: Extracting PROCESSED data...")
    processed_result = extract_processed_data(pdf_text)
    processed_product = processed_result.get("product", {})
    processed_components = processed_result.get("components", [])
    # breakpoint()
    print(f"DEBUG: Processed extraction completed. Product fields: {len(processed_product)}, Components: {len(processed_components)}")
    
    # Step 3: Combine raw and processed data
    combined_product = {}
    
    # Add processed fields
    for key in product_keys:
        combined_product[key] = processed_product.get(key)
    
    # Add raw fields with proper mapping
    raw_field_mapping = {
        "name": "raw_product_name",
        "product_type": "raw_product_type", 
        "code": "raw_code",
        "category": "raw_category",
        "sub_category": "raw_sub_category",
        "style": "raw_style",
        "sku": "raw_sku",
        "weight": "raw_weight",
        "uom": "raw_uom",
        "variation_attribute_size": "raw_variation_attribute_size",
        "variation_attribute_colour": "raw_variation_attribute_colour",
        "attr_category": "raw_attr_category",
        "assembly_supplier": "raw_assembly_supplier",
        "material": "raw_material",
        "year": "raw_year",
        "season": "raw_season",
        "description": "raw_description"
    }
    
    for raw_key, combined_key in raw_field_mapping.items():
        combined_product[combined_key] = raw_product.get(raw_key)
    
    print(f"DEBUG: Combined product has {sum(1 for v in combined_product.values() if v is not None)} non-null fields")
    
    # Combine components
    combined_components = []
    max_components = max(len(processed_components), len(raw_components))
    
    for i in range(max_components):
        combined_comp = {}
        
        # Add processed component fields
        if i < len(processed_components):
            proc_comp = processed_components[i]
            for key in component_keys:
                combined_comp[key] = proc_comp.get(key)
        else:
            for key in component_keys:
                combined_comp[key] = None
        
        # Add raw component fields with proper mapping
        if i < len(raw_components):
            raw_comp = raw_components[i]
            raw_comp_mapping = {
                "code": "raw_component_code",
                "name": "raw_component_name",
                "type": "raw_component_type",
                "composition": "raw_component_composition",
                "supplier": "raw_component_supplier",
                "weight": "raw_component_weight"
            }
            
            for raw_key, combined_key in raw_comp_mapping.items():
                combined_comp[combined_key] = raw_comp.get(raw_key)
        else:
            for raw_key in component_raw_keys:
                combined_comp[raw_key] = None
        
        combined_components.append(combined_comp)
    
    print(f"DEBUG: Combined {len(combined_components)} components")
    
    # Apply additional processing to the product data
    combined_product = process_product_data(combined_product)
    
    # Merge processed data fields into raw data for product
    combined_product = merge_processed_into_raw_product(combined_product)
    
    # Merge processed component weight data into raw component data
    combined_components = merge_processed_into_raw_components(combined_components)
    
    result = {"product": combined_product, "components": combined_components}
    return result


def merge_processed_into_raw_product(combined_product):
    """
    For each product field, if the processed value exists and raw value is missing/empty,
    copy the processed value into the raw field. This ensures that any cleaned/standardized
    data from the processed extraction is available in the raw data as well.
    """
    if not isinstance(combined_product, dict):
        return combined_product
    
    field_mapping = {
        "Product Name": "raw_product_name",
        "product_type": "raw_product_type",
        "code": "raw_code",
        "category": "raw_category",
        "sub_category": "raw_sub_category",
        "style": "raw_style",
        "sku": "raw_sku",
        "weight": "raw_weight",
        "uom": "raw_uom",
        "variation_attribute_size": "raw_variation_attribute_size",
        "variation_attribute_colour": "raw_variation_attribute_colour",
        "attr_category": "raw_attr_category",
        "assembly_supplier": "raw_assembly_supplier",
        "Material": "raw_material",
        "year": "raw_year",
        "season": "raw_season",
        "description": "raw_description"
    }
    
    for processed_key, raw_key in field_mapping.items():
        processed_val = combined_product.get(processed_key)
        raw_val = combined_product.get(raw_key)
        
        # If processed value exists and raw value is empty, fill raw with processed value
        if processed_val is not None and str(processed_val).strip():
            if raw_val is None or str(raw_val).strip() == '':
                combined_product[raw_key] = processed_val
                print(f"DEBUG: Merged product field '{processed_key}' -> '{raw_key}': {processed_val}")
    
    return combined_product


def merge_processed_into_raw_components(combined_components):
    """
    For each component, if processed weight exists and raw weight is missing/empty,
    copy the processed weight into the raw component weight field.
    """
    if not isinstance(combined_components, list):
        return combined_components
    
    for comp in combined_components:
        if not isinstance(comp, dict):
            continue
        
        processed_weight = comp.get("Component Weight")
        raw_weight = comp.get("raw_component_weight")
        
        # If processed weight exists and raw weight is empty, fill raw with processed weight
        if processed_weight is not None and str(processed_weight).strip() and processed_weight != "":
            if raw_weight is None or str(raw_weight).strip() == '':
                comp["raw_component_weight"] = processed_weight
                print(f"DEBUG: Merged component weight for '{comp.get('Component_name', 'Unknown')}': {processed_weight}")
    
    return combined_components



#####################################
# Process PDF File with Chunking
#####################################
def process_pdf_file(pdf_file_path):
    """ Processes PDF: Extracts pages, combines text, chunks, classifies, deduplicates """
    pages = extract_pages_from_pdf(pdf_file_path)
    if not pages:
        product_keys = [
            "Product Name", "product_type", "code", "category", "sub_category", "style",
            "sku", "weight", "uom", "variation_attribute_size", "variation_attribute_colour",
            "attr_category", "assembly_supplier", "Material", "year", "season", "description"
        ]
        product_raw_keys = [
            "raw_product_name", "raw_product_type", "raw_code", "raw_category", "raw_sub_category", "raw_style",
            "raw_sku", "raw_weight", "raw_uom", "raw_variation_attribute_size", "raw_variation_attribute_colour",
            "raw_attr_category", "raw_assembly_supplier", "raw_material", "raw_year", "raw_season", "raw_description"
        ]
        default_product = {k: None for k in product_keys}
        default_product.update({k: None for k in product_raw_keys})
        return {"product": default_product, "components": []}

    product_text = " ".join(text for (i, text) in pages if i <= 3)
    product_result = classify_pdf_data(product_text)
    product_info = product_result.get("product", {})

    full_text = " ".join(text for (_, text) in pages)
    text_chunks = chunk_text(full_text, chunk_size=5000, overlap=1000)
    all_components = []
    for chunk in text_chunks:
        chunk_result = classify_pdf_data(chunk)
        if chunk_result and isinstance(chunk_result.get("components"), list):
            all_components.extend(chunk_result["components"])

    unique_components = {}
    for comp in all_components:
         if not isinstance(comp, dict): continue
         key = comp.get("Component_code") or comp.get("Component_name")
         if key and key not in unique_components:
             unique_components[key] = comp

    components_final = remove_product_component(list(unique_components.values()), product_info)
    return {"product": product_info, "components": components_final}