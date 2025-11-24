from typing import Optional
import tempfile
import os
import json
from fastapi import HTTPException, Request, UploadFile
from OCR import process_pdfs_with_textract
from BOM import extract_product_components, extract_product_components_dict
from main_utils import (
    enforce_single_primary,
    _normalize_uom_display,
    _parse_mass_to_kg,
    extract_component_type_ids,
    validate_client_api_response,
    fetch_attributes_by_subcategory_id,
    get_weight_from_attributes,
    get_best_accessory_gpt,
    fill_component_weight_gpt
)
from sub_category_api import (
    get_category_id,
    get_subcategory_id,
    get_style_id,
    get_component_template_by_subcategory,
    greenstory_library_api,
    client_library_api
)
ORIGIN = os.getenv("ORIGIN") 
REFERER = os.getenv("REFERER")
# -- Custom logger import (logger.py should be in same directory or python path) --
from logger import setup_logger, request_id_ctx

logger = setup_logger("api_calls")  # Logger instance for this file/module

# Ignore FAISS logs for clean output
import logging
logging.getLogger('faiss').setLevel(logging.ERROR)

async def run_bom_lookup(
    request: Request,
    pdf_bytes: bytes,
    xlsx_bytes: Optional[bytes] = None
):
    try:
        # Optionally set request id in context, if available
        request_id = request.headers.get("x-request-id", None)
        if request_id:
            request_id_ctx.set(request_id)

        # Write PDF bytes to temp file
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_pdf:
            tmp_pdf.write(pdf_bytes)
            pdf_path = [tmp_pdf.name]
        logger.debug(f"Temp PDF written to {pdf_path[0]}")

        # Validate PDF by opening it (optional, left empty)
        # with open(pdf_path[0], "rb") as f: pass  # add any validation step if required

        excel_path = None
        excel_files = []
        if xlsx_bytes is not None:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp_xlsx:
                tmp_xlsx.write(xlsx_bytes)
                excel_path = tmp_xlsx.name
            excel_files = [
                UploadFile(filename=os.path.basename(excel_path), file=open(excel_path, "rb"))
            ]
            logger.debug(f"Temp Excel written to {excel_path}")

        # Process PDFs with Textract OCR
        processed_pdf_paths = process_pdfs_with_textract(pdf_path)
        if not processed_pdf_paths:
            logger.error("OCR/Textract failed to process PDFs.")
            raise HTTPException(500, "OCR/Textract failed to process PDFs.")

        pro_pdf_files = [
            UploadFile(
                filename=os.path.basename(path),
                file=open(path, "rb")
            )
            for path in processed_pdf_paths
        ]

        # Extract product components
        bom_data_response = await extract_product_components(pro_pdf_files, excel_files)
        bom_data = json.loads(bom_data_response.body.decode("utf-8"))
        product = bom_data.get("processed_data", {}).get("product", {})
        components = bom_data.get("processed_data", {}).get("components", [])

        # Normalize components and prepare for supplier matching
        normalized_components = []
        for comp in components:
            new_comp = {}
            new_comp["component_code"] = comp.get("Component_code", "")
            new_comp["component_name"] = comp.get("Component_name", "")
            new_comp["component_type"] = comp.get("Component_type", "")
            new_comp["component_composition"] = comp.get("Component_composition", "")
            new_comp["component_supplier"] = comp.get("Component_supplier", "")
            new_comp["is_primary"] = comp.get("is_primary", comp.get("Is_primary", False))
            if "Component Weight" in comp and isinstance(comp["Component Weight"], (int, float)):
                new_comp["component_weight"] = float(comp["Component Weight"])
                new_comp["component_weight_unit"] = comp.get("Component Weight Unit", "kg(s)")
            elif "Component Weight" in comp and isinstance(comp["Component Weight"], str):
                kg_val = _parse_mass_to_kg(comp["Component Weight"])
                if kg_val is not None:
                    new_comp["component_weight"] = round(kg_val, 4)
                    new_comp["component_weight_unit"] = "kg(s)"
                else:
                    new_comp["component_weight"] = "To Be Reviewed"
                    new_comp["component_weight_unit"] = "To Be Reviewed"
            else:
                new_comp["component_weight"] = "To Be Reviewed"
                new_comp["component_weight_unit"] = "To Be Reviewed"
            normalized_components.append(new_comp)

        components = normalized_components
        final_components = fill_component_weight_gpt(components)
        components = enforce_single_primary(final_components)

        unique_component_types = list({(comp.get("component_type") or comp.get("Component_type") or "").strip()
            for comp in components
            if (comp.get("component_type") or comp.get("Component_type"))
        })

        sub_category = product.get("sub_category")
        if not sub_category:
            logger.error("No 'sub_category' found in BOM data.")
            raise HTTPException(400, "No 'sub_category' found in BOM data.")

        category = product.get("category", "")
        style = product.get("style", "")
        incoming_headers = dict(request.headers)
        fwd_headers = {
            "accept": "application/json, text/plain, */*",
            "authorization": incoming_headers.get("authorization", ""),
            "gs-id-token": incoming_headers.get("gs-id-token", ""),
            "gs-refresh-token": incoming_headers.get("gs-refresh-token", ""),
            "content-type": "application/json",
            # "origin": "https://app-dev.greenstory.ca",
            "origin": ORIGIN,
            # "referer": "https://app-dev.greenstory.ca/",
            "referer": REFERER,
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        # Find subcategory_id
        subcategory_id = get_subcategory_id(product["sub_category"], fwd_headers)
        category_id = get_category_id(product["category"], fwd_headers)
        style_id = get_style_id(product["style"], fwd_headers)
        logger.info(f"Category ID: {category_id}, Subcategory ID: {subcategory_id}, Style ID: {style_id}")

        print(f"Calling Component_Type API to get Category:: {category_id}, Subcategory ID :: {subcategory_id} and Style Id on Basis of BOM:: {style_id}")

        # Get component type data and extract IDs
        component_type_data = get_component_template_by_subcategory(subcategory_id, fwd_headers)
        component_analysis = extract_component_type_ids(component_type_data, unique_component_types)
        extracted_ids = component_analysis['extracted_ids']

        # Call component_type APIs
        component_type_api_response = greenstory_library_api(extracted_ids, fwd_headers)
        secondary_component_type_api_response = client_library_api(extracted_ids, fwd_headers)
        is_valid, validation_message = validate_client_api_response(secondary_component_type_api_response)
        if is_valid:
            logger.info(f"Client API response validation: {validation_message}")
        else:
            logger.warning(f"Client API response validation failed: {validation_message}")
            logger.warning(f"Actual response: {secondary_component_type_api_response}")

        # Fetch attributes
        attributes = fetch_attributes_by_subcategory_id(subcategory_id, fwd_headers)

        # Weight mapping - ONLY use attribute weight as fallback if no extracted weight exists
        attr_cat_val = product.get("attr_category", "")
        existing_weight = product.get("weight")
        
        # Check if existing weight is valid (not empty, not "To Be Reviewed", not None)
        has_valid_extracted_weight = (
            existing_weight is not None 
            and existing_weight != "" 
            and existing_weight != "To Be Reviewed"
        )
        
        # Only apply attribute weight if we don't already have a valid extracted weight
        if not has_valid_extracted_weight:
            weight_from_attr = get_weight_from_attributes(attributes, attr_cat_val)
            if weight_from_attr is not None:
                product["weight"] = weight_from_attr
                bom_data["product"] = product
        else:
            logger.info(f"Preserving extracted product weight '{existing_weight}' instead of overwriting with attribute-based weight")
            bom_data["product"] = product

        # -- Prepare product_details --
        raw_product_data = bom_data['raw_data'].get("product", {})
        if isinstance(raw_product_data, list):
            raw_product = raw_product_data[0] if raw_product_data else {}
        elif isinstance(raw_product_data, dict):
            raw_product = raw_product_data
        else:
            logger.error("Invalid format for raw_product in RAW_BOM")
            raise HTTPException(500, "Invalid format for raw_product in RAW_BOM")

        if not isinstance(product, dict):
            logger.error("'product' in bom_data is not a valid dictionary")
            raise HTTPException(500, "'product' in bom_data is not a valid dictionary")

        comments = {}
        for key in set(raw_product_data.keys()) | set(product.keys()):
            if raw_product_data.get(key) != product.get(key):
                comments[key] = "Mismatch"
            else:
                comments[key] = "Match"

        product["uom_id"] = _normalize_uom_display(product.get("uom_id", product.get("uom", "")))

        raw_product_formated = {
            "product_type": raw_product_data.get("product_type", ""),
            "code": raw_product_data.get("code", ""),
            "name": raw_product_data.get("name", ""),
            "category_id": raw_product_data.get("category", ""),
            "sub_category_id": raw_product_data.get("sub_category", ""),
            "style_id": raw_product_data.get("style", ""),
            "additional_attributes[0]": raw_product_data.get("attr_category", []),
            "weight": raw_product_data.get("weight", ""),
            "uom_id": raw_product_data.get("uom", ""),
            "supply_chain_id": " ",
            "sku": raw_product_data.get("sku", ""),
            "variation_attribute_size": raw_product_data.get("variation_attribute_size", ""),
            "variation_attribute_colour": raw_product_data.get("variation_attribute_colour", ""),
            "attr_category": raw_product_data.get("attr_category", ""),
            "assembly_supplier": raw_product_data.get("assembly_supplier", ""),
            "materials": raw_product_data.get("Materials", []),
            "year": raw_product_data.get("year", ""),
            "season": raw_product_data.get("season", ""),
            "description": raw_product_data.get("description", "")
        }
        matched_with_formatted = {
            "product_type": product.get("product_type", ""),
            "code": product.get("code", ""),
            "name": product.get("name", product.get("Product Name", "")),
            "category_id": category_id,
            "sub_category_id": subcategory_id,
            "style_id": style_id,
            "additional_attributes[0]": {"attribute_id": 3, "attribute_values": [product.get("attr_category", "")] if product.get("attr_category") else []},
            "weight": product.get("weight", ""),
            "uom_id": product.get("uom_id", product.get("uom", "")),
            "supply_chain_id": " ",
            "category_name": product.get("category_id", product.get("category", "")),
            "sub_category_name": product.get("sub_category_id", product.get("sub_category", "")),
            "style_name": product.get("style_id", product.get("style", "")),
            "sku": product.get("sku", ""),
            "variation_attribute_size": product.get("variation_attribute_size", ""),
            "variation_attribute_colour": product.get("variation_attribute_colour", ""),
            "assembly_supplier": product.get("assembly_supplier", ""),
            "materials": product.get("Materials", []),
            "year": product.get("year", ""),
            "season": product.get("season", ""),
            "description": product.get("description", "")
        }
        selected_formatted = {
            "product_type": product.get("product_type", ""),
            "code": product.get("code", ""),
            "name": product.get("name", product.get("Product Name", "")),
            "category_id": category_id,
            "sub_category_id": subcategory_id,
            "style_id": style_id,
            "additional_attributes[0]": {"attribute_id": 3, "attribute_values": [product.get("attr_category", "")] if product.get("attr_category") else []},
            "weight": product.get("weight", ""),
            "uom_id": product.get("uom_id", product.get("uom", "")),
            "supply_chain_id": "",
            "category_name": product.get("category_id", product.get("category", "")),
            "sub_category_name": product.get("sub_category_id", product.get("sub_category", "")),
            "style_name": product.get("style_id", product.get("style", "")),
            "sku": product.get("sku", ""),
            "variation_attribute_size": product.get("variation_attribute_size", ""),
            "variation_attribute_colour": product.get("variation_attribute_colour", ""),
            "assembly_supplier": product.get("assembly_supplier", ""),
            "materials": product.get("Materials", []),
            "year": product.get("year", ""),
            "season": product.get("season", ""),
            "description": product.get("description", "")
        }

        product_details = [{
            "extracted": raw_product_formated,
            "matched_with": matched_with_formatted,
            "selected": selected_formatted,
            "match_status": "",
            "match_percentage": "",
        }]

        logger.info("BOM lookup completed successfully.")
        return {
            "product_details": product_details,
            "extracted_components": components,
            "Library_API_Data": secondary_component_type_api_response,
            "Greenstory_Library_Data": component_type_api_response,
            "supplier_matching_results": [],
            "processed_pdf_paths": processed_pdf_paths
        }
    except FileNotFoundError:
        logger.exception("BOM_Output.json file not found.")
        raise HTTPException(500, "BOM_Output.json file not found.")
    except Exception as e:
        logger.exception(f"Unhandled error in run_bom_lookup: {e}")
        raise HTTPException(500, str(e))

