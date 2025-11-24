import json
import math
import string
import re
from rapidfuzz import fuzz
import pdfplumber
from fastapi import HTTPException

# ----------- Logger Integration Start -----------
from logger import setup_logger, request_id_ctx
logger = setup_logger("utils_component")  # Is file/module ke liye logger instance
# ----------- Logger Integration End -------------

def chunk_text(text, chunk_size=5000, overlap=1000):
    """
    Splits the text into chunks of maximum chunk_size characters,
    with an overlap to preserve context.
    """
    if not text:
        logger.warning("chunk_text: Input text is empty or None")
        return []
    chunks = []
    start = 0
    text_len = len(text)
    while start < text_len:
        end = min(start + chunk_size, text_len)
        chunks.append(text[start:end])
        if end == text_len:
            break
        next_start = end - overlap
        if next_start <= start:
            next_start = start + 1
        start = next_start
    logger.debug(f"chunk_text: Text split into {len(chunks)} chunks")
    return chunks

#########################
# Utility JSON Function #
#########################
def safe_json_loads(s):
    """
    Safely loads a JSON string.
    If a JSONDecodeError occurs, it attempts to truncate to the last closing brace.
    """
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        logger.error(f"safe_json_loads: JSONDecodeError, trying partial load")
        idx = s.rfind('}')
        if idx != -1:
            try:
                return json.loads(s[:idx+1])
            except Exception as inner_e:
                logger.exception(f"safe_json_loads: Partial load also failed: {inner_e}")
                return None
        return None
    except Exception as e:
        logger.exception(f"safe_json_loads: Unexpected error: {e}")
        return None

def safe_float(value):
    """
    Ensures a float value is JSON serializable.
    Returns None if the value is NaN, infinity, or invalid.
    """
    if value is None:
        return None
    try:
        float_val = float(value)
        if math.isfinite(float_val):
            return float_val
        else:
            logger.warning(f"safe_float: Value not finite: {value}")
            return None
    except (ValueError, TypeError, OverflowError) as e:
        logger.warning(f"safe_float: Can't convert {value} to float: {e}")
        return None

##############################################
# Helper: Clean Component Names
##############################################
def clean_component_name(name):
    """
    Cleans a component name by lowercasing, stripping whitespace,
    and removing punctuation.
    """
    if not name or not isinstance(name, str):
        logger.warning("clean_component_name: Invalid input for name")
        return ""
    name = name.strip().lower()
    translator = str.maketrans('', '', string.punctuation)
    return name.translate(translator)

##############################################
# Helper: Remove Product-Like Components
##############################################
def remove_product_component(components, product):
    """
    Removes any component whose name is too similar to the product's name.
    Uses a fuzzy matching threshold of 90%.
    """
    if not isinstance(product, dict) or not product.get("Product Name"):
        logger.warning("remove_product_component: Invalid product object or missing 'Product Name'")
        return components
    prod_name = product.get("Product Name")
    if not isinstance(prod_name, str):
        logger.warning("remove_product_component: 'Product Name' is not a string")
        return components
    prod_name_cleaned = clean_component_name(prod_name)
    if not prod_name_cleaned:
        logger.warning("remove_product_component: Cleaned product name empty")
        return components

    filtered = []
    for comp in components:
        if not comp or not isinstance(comp, dict):
            continue
        comp_name = comp.get("Component_name")
        if not comp_name or not isinstance(comp_name, str):
            continue

        comp_name_cleaned = clean_component_name(comp_name)
        if not comp_name_cleaned:
            filtered.append(comp)
            continue

        if fuzz.ratio(prod_name_cleaned, comp_name_cleaned) < 90:
            filtered.append(comp)
    logger.info(f"remove_product_component: {len(components)-len(filtered)} components filtered out")
    return filtered

##############################################
# Helper: Parse Weight
##############################################
def parse_weight(weight_value):
    """
    Parses a weight value from a string or numeric value.
    Keeps decimals and returns a float.
    If parsing fails, returns None.
    """
    if isinstance(weight_value, (int, float)):
        return safe_float(weight_value)

    if isinstance(weight_value, str):
        try:
            filtered = "".join(c for c in weight_value if c.isdigit() or c == '.')
            if filtered and filtered != '.':
                if filtered.count('.') <= 1:
                    return safe_float(filtered)
            return None
        except ValueError as e:
            logger.warning(f"parse_weight: ValueError for {weight_value}: {e}")
            return None
        except Exception as exc:
            logger.exception(f"parse_weight: Unexpected error for {weight_value}: {exc}")
            return None
    else:
        logger.warning(f"parse_weight: Unexpected weight_value type {type(weight_value)}")
        return None

###############################
# PDF Extraction and Chunking #
###############################
def extract_pages_from_pdf(pdf_file_path):
    """
    Extract text from each page of the PDF file.
    Returns a list of tuples: (page_number, text)
    """
    pages = []
    try:
        with pdfplumber.open(pdf_file_path) as pdf:
            for i, page in enumerate(pdf.pages, start=1):
                page_text = page.extract_text()
                if page_text:
                    pages.append((i, page_text.strip()))
    except Exception as e:
        logger.exception(f"extract_pages_from_pdf: Error extracting PDF pages from {pdf_file_path}: {e}")
        raise HTTPException(status_code=500, detail=f"Error extracting PDF pages: {e}")
    logger.info(f"extract_pages_from_pdf: Extracted {len(pages)} pages from {pdf_file_path}")
    return pages

##############################################
# Helper: Process Product Data
##############################################
def process_product_data(product_data):
    """
    Processes raw product data into standardized processed fields.
    Takes a product dictionary and ensures proper formatting for processed fields.
    """
    if not isinstance(product_data, dict):
        logger.warning("process_product_data: Input product_data is not dict")
        return product_data

    processed_product = product_data.copy()
    if not processed_product.get("Product Name"):
        raw_name = processed_product.get("raw_product_name")
        if raw_name:
            processed_product["Product Name"] = str(raw_name).strip()
    processed_product["category"] = "apparels"

    size_info = processed_product.get("variation_attribute_size") or processed_product.get("raw_variation_attribute_size") or ""
    color_info = processed_product.get("variation_attribute_colour") or processed_product.get("raw_variation_attribute_colour") or ""
    if size_info or color_info:
        processed_product["product_type"] = "variant"
    else:
        processed_product["product_type"] = "Single"

    if not processed_product.get("code"):
        raw_code = processed_product.get("raw_code")
        if raw_code and isinstance(raw_code, str):
            numeric_code = ''.join(c for c in raw_code if c.isdigit())
            if numeric_code:
                processed_product["code"] = numeric_code

    if not processed_product.get("sku"):
        raw_sku = processed_product.get("raw_sku")
        if raw_sku and isinstance(raw_sku, str):
            clean_sku = ''.join(c for c in raw_sku if c.isalnum())
            if clean_sku:
                processed_product["sku"] = clean_sku

    if not processed_product.get("weight"):
        raw_weight = processed_product.get("raw_weight")
        if raw_weight:
            parsed_weight = parse_weight(raw_weight)
            if parsed_weight is not None:
                processed_product["weight"] = str(parsed_weight)

    if not processed_product.get("uom"):
        raw_uom = processed_product.get("raw_uom")
        if raw_uom and isinstance(raw_uom, str):
            uom_lower = raw_uom.lower().strip()
            if 'kg' in uom_lower:
                processed_product["uom"] = "kg(s)"
            elif 'gram' in uom_lower and 'milligram' not in uom_lower:
                processed_product["uom"] = "gram(s)"
            elif 'milligram' in uom_lower or 'mg' in uom_lower:
                processed_product["uom"] = "milligram(s)"

    if not processed_product.get("variation_attribute_size"):
        raw_size = processed_product.get("raw_variation_attribute_size")
        if raw_size and isinstance(raw_size, str):
            size_upper = raw_size.upper()
            standard_sizes = ["XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL"]
            found_sizes = [size for size in standard_sizes if size in size_upper]
            if found_sizes:
                processed_product["variation_attribute_size"] = "-".join(sorted(found_sizes, key=lambda x: standard_sizes.index(x)))
            else:
                processed_product["variation_attribute_size"] = raw_size.strip()

    if not processed_product.get("variation_attribute_colour"):
        raw_color = processed_product.get("raw_variation_attribute_colour")
        if raw_color and isinstance(raw_color, str):
            colors = [color.strip().title() for color in raw_color.split(',') if color.strip()]
            if colors:
                processed_product["variation_attribute_colour"] = ", ".join(colors)
            else:
                processed_product["variation_attribute_colour"] = raw_color.strip().title()

    if not processed_product.get("attr_category"):
        raw_attr = processed_product.get("raw_attr_category")
        if raw_attr and isinstance(raw_attr, str):
            attr_lower = raw_attr.lower()
            if 'men' in attr_lower and 'women' not in attr_lower:
                processed_product["attr_category"] = "Men"
            elif 'women' in attr_lower:
                processed_product["attr_category"] = "Women"
            elif 'boy' in attr_lower:
                processed_product["attr_category"] = "Boys"
            elif 'girl' in attr_lower:
                processed_product["attr_category"] = "Girls"
            elif 'kid' in attr_lower or 'child' in attr_lower:
                processed_product["attr_category"] = "Kids"
            else:
                processed_product["attr_category"] = raw_attr.title()

    if not processed_product.get("assembly_supplier"):
        raw_supplier = processed_product.get("raw_assembly_supplier")
        if raw_supplier and isinstance(raw_supplier, str):
            supplier_parts = raw_supplier.split()
            if supplier_parts:
                supplier_name_parts = []
                for part in supplier_parts:
                    if '@' in part or part.isdigit() or 'COO:' in part.upper():
                        break
                    supplier_name_parts.append(part)
                if supplier_name_parts:
                    processed_product["assembly_supplier"] = " ".join(supplier_name_parts)
                else:
                    processed_product["assembly_supplier"] = supplier_parts[0]

    if not processed_product.get("sub_category"):
        raw_sub_category = processed_product.get("raw_sub_category")
        if raw_sub_category and isinstance(raw_sub_category, str):
            sub_cat_lower = raw_sub_category.lower()
            if 't-shirt' in sub_cat_lower or 'tshirt' in sub_cat_lower or 'tee' in sub_cat_lower:
                processed_product["sub_category"] = "T-Shirts"
            elif 'jean' in sub_cat_lower:
                processed_product["sub_category"] = "Jeans"
            elif 'jacket' in sub_cat_lower:
                processed_product["sub_category"] = "Jackets"
            elif 'shirt' in sub_cat_lower and 't-shirt' not in sub_cat_lower:
                processed_product["sub_category"] = "Shirts"
            elif 'pant' in sub_cat_lower or 'trouser' in sub_cat_lower:
                processed_product["sub_category"] = "Pants"
            elif 'dress' in sub_cat_lower:
                processed_product["sub_category"] = "Dresses"
            elif 'skirt' in sub_cat_lower:
                processed_product["sub_category"] = "Skirts"
            elif 'hoodie' in sub_cat_lower or 'sweatshirt' in sub_cat_lower:
                processed_product["sub_category"] = "Hoodies"
            else:
                processed_product["sub_category"] = raw_sub_category.title()

    if not processed_product.get("style"):
        raw_style = processed_product.get("raw_style")
        if raw_style and isinstance(raw_style, str):
            style_lower = raw_style.lower()
            if 'crew' in style_lower and 'neck' in style_lower:
                processed_product["style"] = "crew-neck"
            elif 'v-neck' in style_lower or 'vneck' in style_lower:
                processed_product["style"] = "v-neck"
            elif 'polo' in style_lower:
                processed_product["style"] = "polo"
            elif 'button' in style_lower:
                processed_product["style"] = "button-down"
            elif 'hood' in style_lower:
                processed_product["style"] = "hooded"
            else:
                processed_product["style"] = raw_style.lower().replace(' ', '-')

    if not processed_product.get("Material"):
        raw_material = processed_product.get("raw_material")
        if raw_material and isinstance(raw_material, str):
            processed_product["Material"] = raw_material.strip()

    if not processed_product.get("year"):
        for field in [processed_product.get("raw_product_name"), processed_product.get("Product Name")]:
            if field and isinstance(field, str):
                year_match = re.search(r'20\d{2}', field)
                if year_match:
                    processed_product["year"] = year_match.group()
                    break

    if not processed_product.get("season"):
        for field in [processed_product.get("raw_product_name"), processed_product.get("Product Name")]:
            if field and isinstance(field, str):
                field_lower = field.lower()
                if 'spring' in field_lower or 'summer' in field_lower:
                    processed_product["season"] = "Spring/Summer"
                    break
                elif 'fall' in field_lower or 'winter' in field_lower or 'autumn' in field_lower:
                    processed_product["season"] = "Fall/Winter"
                    break

    if not processed_product.get("description"):
        product_name = processed_product.get("Product Name")
        if product_name:
            processed_product["description"] = f"Product: {product_name}"

    logger.info(f"process_product_data: Processed product for code={processed_product.get('code', 'N/A')}")
    return processed_product
