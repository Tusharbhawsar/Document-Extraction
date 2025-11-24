from fastapi import UploadFile, File, HTTPException
from fastapi.responses import JSONResponse
from typing import List
import openai
import pandas as pd
import json
import os
from dotenv import load_dotenv
from rapidfuzz import fuzz
import tempfile
from pathlib import Path
import re as _re
from BOM_utils import safe_float, clean_component_name
from excel_extract import excel_matching_extractor, process_excel_file
from PDF_extract_and_process import process_pdf_file

# ----------- Logger Integration Start -----------
from logger import setup_logger, request_id_ctx
logger = setup_logger("extract_components")
# ----------- Logger Integration End -------------

# Load environment variables
load_dotenv()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
if not OPENAI_API_KEY:
    logger.critical("OPENAI_API_KEY not found in the environment. Please set it in your .env file.")
    raise Exception("OPENAI_API_KEY not found in the environment. Please set it in your .env file.")
openai.api_key = OPENAI_API_KEY

import logging
logging.getLogger('faiss').setLevel(logging.ERROR)

_UOM_TO_KG = {
    "kg": 1.0, "kilogram": 1.0, "kilograms": 1.0,
    "g": 0.001, "gram": 0.001, "grams": 0.001,
    "mg": 1e-6, "milligram": 1e-6, "milligrams": 1e-6,
    "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237, "pounds": 0.45359237,
    "oz": 0.028349523125, "ounce": 0.028349523125, "ounces": 0.028349523125,
}

def parse_mass_to_kg(value):
    """
    Parse a weight with unit and return kilograms (float).
    """
    if value is None:
        return None

    s = str(value).replace("\xa0", " ").strip()
    if _re.search(r'(%|\bgsm\b|g/?m2|g/?m²|g\s*m-2|tex|denier|cm|mm|in|yd|m²|\bea\b|\bset\b)', s, _re.I):
        return None
    s = s.replace(",", "")

    m = _re.search(r'([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)?', s)
    if not m:
        return None

    try:
        num = float(m.group(1))
    except ValueError:
        return None

    unit = (m.group(2) or "").lower()
    unit = {"kgs": "kg", "grams": "g", "milligrams": "mg",
            "pounds": "lb", "ounces": "oz"}.get(unit, unit)

    if unit == "":
        return safe_float(num / 1000.0)

    factor = _UOM_TO_KG.get(unit)
    if factor is None:
        return None

    return safe_float(num * factor)

#####################################
# API Endpoints
#####################################

async def extract_product_components(
    pdf_files: List[UploadFile] = File(..., description="PDF files to process"),
    excel_files: List[UploadFile] = File([], description="Excel files for weight matching")
):
    """
    Extract product and component information from PDF files and optionally match weights from Excel files.
    """

    # Validate inputs
    if not pdf_files:
        logger.error("No PDF files provided in request")
        raise HTTPException(status_code=400, detail="At least one PDF file is required")

    logger.info(f"pdf_files: type={type(pdf_files)}, length={len(pdf_files) if hasattr(pdf_files, '__len__') else 'N/A'}")
    logger.info(f"excel_files: type={type(excel_files)}, length={len(excel_files) if hasattr(excel_files, '__len__') else 'N/A'}")

    # Ensure we have lists
    if not isinstance(pdf_files, list):
        pdf_files = [pdf_files] if pdf_files else []

    if not isinstance(excel_files, list):
        excel_files = [excel_files] if excel_files else []

    if not pdf_files:
        logger.error("PDF list found empty even after wrapping.")
        raise HTTPException(status_code=400, detail="At least one PDF file is required")

    logger.info("Starting file processing...")
    pdf_data = None
    excel_texts = []
    excel_dfs = []

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir)

        # Process PDF files
        pdf_file_processed = False
        for pdf_file in pdf_files:
            if not pdf_file.filename.lower().endswith('.pdf'):
                logger.warning(f"Non-PDF file skipped: {pdf_file.filename}")
                continue

            if pdf_file_processed:
                logger.info(f"Skipping extra PDF: {pdf_file.filename} (Only first processed)")
                continue

            pdf_temp_path = temp_path / pdf_file.filename
            with open(pdf_temp_path, "wb") as buffer:
                content = await pdf_file.read()
                buffer.write(content)

            logger.info(f"Processing PDF file: {pdf_file.filename}")
            try:
                pdf_data = process_pdf_file(pdf_temp_path)
                pdf_file_processed = True
                logger.info(f"Successfully processed PDF: {pdf_file.filename}")
            except Exception as e:
                logger.error(f"Error processing PDF {pdf_file.filename}: {str(e)}")
                continue

        if not pdf_file_processed:
            logger.error("No PDF file successfully processed.")
            raise HTTPException(status_code=400, detail="No PDF file was successfully processed")

        # Process Excel files if provided
        if excel_files:
            for excel_file in excel_files:
                if not excel_file.filename.lower().endswith('.xlsx'):
                    logger.warning(f"Non-Excel file skipped: {excel_file.filename}")
                    continue

                excel_temp_path = temp_path / excel_file.filename
                with open(excel_temp_path, "wb") as buffer:
                    content = await excel_file.read()
                    buffer.write(content)

                logger.info(f"Processing Excel file: {excel_file.filename}")
                try:
                    etext, df = process_excel_file(excel_temp_path)
                    if etext:
                        excel_texts.append(etext)
                    if df is not None:
                        excel_dfs.append(df)
                    logger.info(f"Successfully processed Excel: {excel_file.filename}")
                except Exception as e:
                    logger.error(f"Error processing Excel {excel_file.filename}: {str(e)}")
                    continue

    if not pdf_data or pdf_data.get("product") is None:
        logger.error("No product data extracted from PDF.")
        raise HTTPException(status_code=500, detail="No product data extracted from PDF")

    product_final = pdf_data.get("product", {})
    components_final = pdf_data.get("components", [])

    if not components_final:
        logger.warning("No components extracted from PDF.")
    elif excel_texts:
        combined_excel_text = "\n".join(excel_texts)
        logger.info("Using Excel data for component weight matching.")

        logger.info("Attempting weight matching via AI...")
        weight_mapping = excel_matching_extractor(components_final, combined_excel_text)
        logger.info(f"AI matching completed. Results: {len(weight_mapping)} mappings received from AI.")

        assigned_ai = 0
        needs_review_after_ai = 0
        for comp in components_final:
            comp_name = comp.get("Component_name")
            if not comp_name:
                comp["Component Weight"] = "To Be Reviewed"
                logger.warning("Component missing name - marked 'To Be Reviewed'.")
                needs_review_after_ai += 1
                continue

            assigned_weight_or_status = weight_mapping.get(comp_name, "To Be Reviewed")

            if isinstance(assigned_weight_or_status, (int, float)):
                safe_weight = safe_float(assigned_weight_or_status)
                if safe_weight is not None:
                    comp["Component Weight"] = safe_weight
                    comp["Component Weight Unit"] = "kg(s)"
                else:
                    comp["Component Weight"] = "To Be Reviewed"
                    comp["Component Weight Unit"] = "To Be Reviewed"
            elif isinstance(assigned_weight_or_status, dict):
                w = safe_float(assigned_weight_or_status.get("weight"))
                u = assigned_weight_or_status.get("unit") or "kg(s)"
                if w is not None:
                    comp["Component Weight"] = w
                    comp["Component Weight Unit"] = u
                else:
                    comp["Component Weight"] = "To Be Reviewed"
                    comp["Component Weight Unit"] = "To Be Reviewed"
            else:
                comp["Component Weight"] = "To Be Reviewed"
                comp["Component Weight Unit"] = "To Be Reviewed"

        logger.info(f"AI Weighting Summary: Assigned={assigned_ai}, Needs Review (after AI)={needs_review_after_ai}")

        if needs_review_after_ai > 0 and excel_dfs:
            logger.info("Applying fallback fuzzy matching for components still needing review...")
            assigned_fuzzy = 0
            reviewed_by_fuzzy = 0

            for comp in components_final:
                if comp.get("Component Weight") == "To Be Reviewed":
                    reviewed_by_fuzzy += 1
                    comp_name = comp.get("Component_name")
                    if not comp_name: continue

                    cleaned_comp_name = clean_component_name(comp_name)
                    if not cleaned_comp_name: continue

                    best_match_text = None
                    best_score = 0
                    best_weight = None
                    best_row_cells = None

                    for df_idx, df in enumerate(excel_dfs):
                        for row_idx, row in df.iterrows():
                            row_cells = [str(row.iloc[c]) if c < len(row) else "" for c in range(len(row))]
                            for col_idx in range(min(2, len(row))):
                                cell_value = str(row.iloc[col_idx])
                                cleaned_cell_value = clean_component_name(cell_value)
                                if not cleaned_cell_value:
                                    continue
                                score = fuzz.ratio(cleaned_comp_name, cleaned_cell_value)
                                if score > best_score and score >= 70:
                                    parsed = None
                                    if len(row) > 0:
                                        parsed = parse_mass_to_kg(row.iloc[len(row)-1])
                                    if parsed is None:
                                        for cell in row_cells:
                                            parsed = parse_mass_to_kg(cell)
                                            if parsed is not None:
                                                break
                                    best_score = score
                                    best_match_text = cell_value
                                    best_weight = parsed
                                    best_row_cells = row_cells

                    if best_weight is not None:
                        comp["Component Weight"] = best_weight
                        logger.info(f"[FUZZY] '{comp_name}' -> '{best_match_text}' ; weight={best_weight} kg")
                        assigned_fuzzy += 1
                    else:
                        logger.info(f"[FUZZY] '{comp_name}' -> matched text='{best_match_text}' but no parseable mass; row={best_row_cells}")

            final_needs_review = needs_review_after_ai - assigned_fuzzy
            logger.info(f"Fuzzy Fallback Summary: Processed {reviewed_by_fuzzy} items. Assigned={assigned_fuzzy}. Now Needs Review={final_needs_review}")
        elif needs_review_after_ai == 0:
            logger.info("No components needed review after AI matching. Skipping fuzzy fallback.")
        elif not excel_dfs:
            logger.info("Skipping fuzzy matching fallback as no Excel DataFrames were loaded.")

    else:
        if components_final:
            logger.info("No Excel data available; preserving extracted component weights from PDF and marking missing ones 'To Be Reviewed'.")
            for comp in components_final:
                current_weight = comp.get("Component Weight")
                # If there's no extracted weight (None/empty string), mark for review
                if current_weight is None or (isinstance(current_weight, str) and current_weight.strip() == ""):
                    comp["Component Weight"] = "To Be Reviewed"
                    # ensure unit is explicit when weight is unknown
                    comp["Component Weight Unit"] = comp.get("Component Weight Unit", "To Be Reviewed")
                else:
                    # preserve extracted weight; ensure a unit exists for numeric weights
                    if isinstance(current_weight, (int, float)):
                        comp.setdefault("Component Weight Unit", "kg(s)")

    # logger.info("Filtering final components by Component_code validity...")
    # filtered_components = []
    # invalid_code_count = 0
    # component_raw_keys = [
    #     "raw_component_code", "raw_component_name", "raw_component_type", "raw_component_composition",
    #     "raw_component_supplier", "raw_component_weight"
    # ]

    # for comp in components_final:
    #     code = comp.get("Component_code", "")
    #     if isinstance(code, str) and code.isdigit() and len(code) >= 8:
    #         for raw_key in component_raw_keys:
    #             if raw_key not in comp:
    #                 comp[raw_key] = None
    #         filtered_components.append(comp)
    #     else:
    #         invalid_code_count += 1
    #         logger.warning(f"Component '{comp.get('Component_name', 'N/A')}' removed due to invalid code '{code}'.")
    # logger.info(f"Final component count after code filtering: {len(filtered_components)}. Removed {invalid_code_count}.")
    
    # Component_code filtering removed — keep all components
    filtered_components = components_final

    # Preserve expected raw keys so later code doesn't break
    component_raw_keys = [
        "raw_component_code", "raw_component_name", "raw_component_type", "raw_component_composition",
        "raw_component_supplier", "raw_component_weight"
    ]
    for comp in filtered_components:
        for k in component_raw_keys:
            comp.setdefault(k, None)

    
    
    
    
    product_columns = [
        "Product Name", "product_type", "code", "category", "sub_category", "style",
        "sku", "weight", "year", "uom", "variation_attribute_size", "variation_attribute_colour",
        "attr_category", "assembly_supplier", "Material"
    ]
    product_raw_columns = [
        "raw_product_name", "raw_product_type", "raw_code", "raw_category", "raw_sub_category", "raw_style",
        "raw_sku", "raw_weight", "raw_year", "raw_uom", "raw_variation_attribute_size", "raw_variation_attribute_colour",
        "raw_attr_category", "raw_assembly_supplier", "raw_material"
    ]

    if not isinstance(product_final, dict):
        product_final = {}
    for col in product_columns:
        product_final.setdefault(col, None)
    for col in product_raw_columns:
        product_final.setdefault(col, None)

    for comp in filtered_components:
        weight = comp.get("Component Weight")
        if isinstance(weight, (int, float)):
            safe_weight = safe_float(weight)
            if safe_weight is None:
                comp["Component Weight"] = "To Be Reviewed"
                logger.warning(f"Component '{comp.get('Component_name', 'N/A')}' had invalid weight - marked 'To Be Reviewed'.")

    processed_product = {}
    raw_product = {}

    product_processed_keys = [
        "Product Name", "product_type", "code", "category", "sub_category", "style",
        "sku", "weight", "uom", "variation_attribute_size", "variation_attribute_colour",
        "attr_category", "assembly_supplier", "Material", "year", "season", "description"
    ]

    product_raw_keys = [
        "raw_product_name", "raw_product_type", "raw_code", "raw_category", "raw_sub_category", "raw_style",
        "raw_sku", "raw_weight", "raw_year", "raw_uom", "raw_variation_attribute_size", "raw_variation_attribute_colour",
        "raw_attr_category", "raw_assembly_supplier", "raw_material"
    ]

    for key in product_processed_keys:
        processed_product[key] = product_final.get(key)

    for key in product_raw_keys:
        if key.startswith('raw_product_'):
            clean_key = key.replace('raw_product_', '')
        else:
            clean_key = key.replace('raw_', '')
        raw_value = product_final.get(key)
        raw_product[clean_key] = raw_value

    non_null_raw_fields = sum(1 for v in raw_product.values() if v is not None)
    logger.debug(f"Raw product has {non_null_raw_fields} non-null fields out of {len(raw_product)} total fields")
    logger.info("Now Calling Categorization API...")

    processed_components = []
    raw_components = []

    component_processed_keys = [
        "Component_code", "Component_name", "Component_type", "Component_composition",
        "Component_supplier", "Component Weight", "is_primary"
    ]

    component_raw_keys = [
        "raw_component_code", "raw_component_name", "raw_component_type", "raw_component_composition",
        "raw_component_supplier", "raw_component_weight", "is_primary"
    ]

    for comp in filtered_components:
        processed_comp = {}
        for key in component_processed_keys:
            processed_comp[key] = comp.get(key)
        processed_components.append(processed_comp)

        raw_comp = {}
        for key in component_raw_keys:
            clean_key = key.replace('raw_component_', '')
            raw_comp[clean_key] = comp.get(key)
        raw_components.append(raw_comp)

    logger.info("Extraction completed successfully. Ready to return JSONResponse.")
    return JSONResponse(content={
        "processed_data": {
            "product": processed_product,
            "components": processed_components
        },
        "raw_data": {
            "product": raw_product,
            "components": raw_components
        },
        "summary": {
            "total_components": len(filtered_components),
            "components_with_weights": len([c for c in filtered_components if isinstance(c.get("Component Weight"), (int, float))]),
            "components_to_review": len([c for c in filtered_components if c.get("Component Weight") == "To Be Reviewed"])
        }
    })

async def extract_product_components_dict(
    pdf_files: List[UploadFile] = File(..., description="PDF files to process"),
    excel_files: List[UploadFile] = File([], description="Excel files for weight matching")
):
    """
    Internal function that returns the data as a dict instead of JSONResponse.
    Used for internal API calls within the application.
    """
    json_response = await extract_product_components(pdf_files, excel_files)
    response_content = json_response.body.decode('utf-8')
    logger.info("Returning dict from extract_product_components_dict.")
    return json.loads(response_content)
