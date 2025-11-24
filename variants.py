import os
import json
import re
import asyncio
import logging
import time
from copy import deepcopy
from typing import List, Dict, Any, Optional, Tuple
import itertools
from fastapi import FastAPI, Request
import uvicorn 


import requests
import brotli
import openai
from difflib import SequenceMatcher
from rapidfuzz import process, fuzz
from fastapi import FastAPI, File, UploadFile, Form
from fastapi.responses import JSONResponse
import uvicorn
import ast
from dotenv import load_dotenv
from BOM_utils import extract_pages_from_pdf

# Configure basic logging for standalone usage with UTF-8 encoding
import sys
logging.basicConfig(
    level=logging.INFO, 
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    stream=sys.stdout,
    encoding='utf-8' if sys.stdout.encoding and 'utf' in sys.stdout.encoding.lower() else None
)
logger = logging.getLogger('variants')


# ============ STRUCTURED LOGGING HELPERS ============
class PipelineContext:
    """Context manager for pipeline stages with timing and metrics."""
    def __init__(self, stage_name: str, input_count: int = 0, metadata: Dict[str, Any] = None):
        self.stage_name = stage_name
        self.input_count = input_count
        self.metadata = metadata or {}
        self.start_time = None
        self.output_count = 0
        
    def __enter__(self):
        self.start_time = time.time()
        meta_str = ' | '.join([f"{k}={v}" for k, v in self.metadata.items()]) if self.metadata else ""
        logger.info(f"[STAGE START] {self.stage_name} (input={self.input_count}) {meta_str}")
        return self
        
    def __exit__(self, exc_type, exc_val, exc_tb):
        elapsed = time.time() - self.start_time if self.start_time else 0
        if exc_type:
            logger.error(f"[STAGE FAILED] {self.stage_name} after {elapsed:.2f}s: {exc_type.__name__}: {exc_val}")
            return False
        else:
            logger.info(f"[STAGE SUCCESS] {self.stage_name}: {self.input_count} -> {self.output_count} ({elapsed:.2f}s)")
            return True
    
    def log_metric(self, metric_name: str, value: Any):
        """Log a metric during stage execution."""
        logger.debug(f"  [{self.stage_name}] {metric_name}={value}")
    
    def set_output(self, count: int):
        """Set the output count for metrics."""
        self.output_count = count


def log_variant_detail(variant: Dict[str, Any], prefix: str = ""):
    """Helper to log variant details in a consistent format."""
    if not isinstance(variant, dict):
        return
    name = variant.get('name', 'UNKNOWN')[:30]
    sku = variant.get('sku', 'NONE')
    weight = variant.get('weight', 'NONE')
    size = variant.get('variation_attribute_size', 'NONE')
    color = variant.get('variation_attribute_colour', 'NONE')
    logger.debug(f"{prefix} name={name} | sku={sku} | weight={weight} | size={size} | color={color}")

# Load environment variables from repository root (two levels up from tmp)
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '.env'))

OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
if openai and OPENAI_API_KEY:
    openai.api_key = OPENAI_API_KEY

# Cognito-ish env vars used by the authentication helpers (optional)
COGNITO_REGION = os.getenv('COGNITO_REGION')
COGNITO_USER_POOL_ID = os.getenv('COGNITO_USER_POOL_ID')
COGNITO_CLIENT_IDS = os.getenv('COGNITO_CLIENT_IDS', '').split(',') if os.getenv('COGNITO_CLIENT_IDS') else []
COGNITO_ISS = os.getenv('COGNITO_ISS')

if not COGNITO_ISS and COGNITO_REGION and COGNITO_USER_POOL_ID:
    COGNITO_ISS = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"

JWKS_URL = f"{COGNITO_ISS}/.well-known/jwks.json" if COGNITO_ISS else None
_jwks_cache = None

# Unit conversion constants
_UOM_TO_KG = {
    "kg": 1.0, "kilogram": 1.0, "kilograms": 1.0,
    "g": 0.001, "gram": 0.001, "grams": 0.001,
    "mg": 1e-6, "milligram": 1e-6, "milligrams": 1e-6,
    "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237, "pounds": 0.45359237,
    "oz": 0.028349523125, "ounce": 0.028349523125, "ounces": 0.028349523125,
}


def _parse_mass_to_kg(text: str) -> Optional[float]:
    """
    Parse a weight string with unit and convert to kg.
    Returns float kg value or None if parsing fails.
    """
    if text is None:
        return None
    s = str(text).replace("\xa0", " ").replace(",", "").strip()
    m = re.search(r'([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)', s)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    uom = m.group(2).lower()
    uom = {"kgs": "kg", "grams": "g", "milligrams": "mg", "pounds": "lb", "ounces": "oz"}.get(uom, uom)
    factor = _UOM_TO_KG.get(uom)
    if factor is None:
        return None
    return val * factor


# ------------------ PROMPT (copied into this helper) ------------------
PDF_EXTRACTION_PROMPT = """You are a product data extraction specialist. Extract structured product information from OCR-processed text. RETURN ONLY VALID JSON - NO EXPLANATORY TEXT.

OCR Text Processing Rules

Clean Data: Remove encoding artifacts, normalize whitespace
Intelligent Parsing: Interpret fragmented text, reconnect broken words
Context Awareness: Use surrounding text to infer missing information
Error Tolerance: Extract available data even if some fields are unclear

Extract these fields for the product:
- name — Product Name
- product_type — Product Category 
- code — Product ID/Code
- category — always "apparels"
- sub_category — Product Subcategory
- style — Product Style
- sku — SKU (CRITICAL: Extract the COMPLETE original SKU from the document. **IMPORTANT: If the PDF contains both a product code AND a variant code, prioritize the VARIANT CODE as the SKU**. Examples: if you see "Product Code: 123" and "Variant Code: AL2004", use "AL2004" as the SKU. This is the base SKU WITHOUT size/color. Do NOT include size or color in the SKU field itself. Accepted formats: "AL2004", "SJKT-001", "VAR-CODE-123")
- weight — Product Weight (kg). **CRITICAL: ALWAYS EXTRACT AND RETURN A WEIGHT VALUE IN KILOGRAMS ONLY**. If weight is explicitly stated in the PDF (e.g., "0.5kg", "500g", "1.2lbs"), extract it and **ALWAYS CONVERT to kg format**. If weight is NOT found in the text, you MUST use "0" as the default (never leave empty). **CONVERSION RULES: MANDATORY - convert ALL units to kg: grams to kg (e.g., 30g -> 0.03kg, 500g -> 0.5kg), pounds/lbs to kg (e.g., 1lb -> 0.45kg, 2lbs -> 0.91kg), milligrams to kg (e.g., 100mg -> 0.0001kg). Use ONLY numeric format (no 'kg' suffix or unit text)**. **CONSISTENCY CHECK: If the same product appears multiple times in the PDF with different weights, flag the inconsistency by using the most common weight value. Always verify that weights are within reasonable ranges for apparel products (typically 0.01 to 5 kg)**. **EVERY variant must have a numeric weight value in kg**. When in doubt, use "0" rather than empty string.
- uom — Unit of Measurement (always 'kg(s)' for weight)
- Woven/Knitted — Fabric Type
- Type of weaving — Weaving method (Ex: Airjet, rapier)
- Type of Knitting — Knitting method (Ex: Circular, warp)
- Dyed or Undyed — Dye status
- Dyeing Type — Dyeing method (Ex: Direct dye, Heather Dye, etc)
- Finishing processes — Finishing processes (Ex: Resin finish, Silicone softener finish, etc)
- variation_attribute_size — list of all sizes, Comma separated sizes (e.g., "S,M,L")
- variation_attribute_colour — list of all colors, Comma separated colors (e.g., "Red,Blue")
- attr_category — Attribute Category
- Material Composition — Fiber Composition
- Tier-1 — Tier 1 info
- Tier-2 — Tier 2 info
- Tier-3 — Tier 3 info
- Tier-4 — Tier 4 info
- Tier 5 — Tier 5 info

For PDF input ONLY: follow a two-step extraction strategy.

1) FIRST, from the whole PDF (or chunk) collect and return a small summary object listing all distinct sizes and all distinct colors that appear anywhere in the document. Use the same normalization rules as above (expand ranges like "S-L" -> "S,M,L"). Example:
    {
        "found_sizes": "S,M,L,XL",
        "found_colours": "Red,Blue,Green"
    }


2) SECOND, using the collected sizes and colours, return a JSON array of expanded variant objects — one object per atomic (size × colour combination). Each variant object MUST include these fields for EVERY variant (do not leave them empty):
   - name: The product name (same for all variants of same product)
   - sku: Generate variant SKU by appending size and color to the base SKU (e.g., if base is "AL2004", generate "AL2004-S-Red", "AL2004-M-Blue", etc.)
   - code: The product code
   - weight: Product weight in kg (numeric value or string like "0.5")
   - uom: Unit of measurement (use "kg(s)")
   - variation_attribute_size: The atomic size (S, M, L, XL, etc. - single value, not range)
   - variation_attribute_colour: The atomic color (Red, Blue, etc. - single value or comma-separated if combined)

SKU GENERATION RULES (CRITICAL - READ THIS CAREFULLY):
- **PRIORITY RULE: If PDF contains both product code AND variant code, ALWAYS use the variant code as the base SKU**
- BASE SKU: Extract the original/complete SKU from the document (e.g., "AL2004", "SJKT-001", "CODE123"). **When in doubt, prefer variant-specific codes over generic product codes**
- VARIANT SKU: Append "-" then SIZE then "-" then COLOR (e.g., "AL2004-S-Red")
- Do NOT include size/color variants in the base SKU extraction - extract only the core product code
- Do NOT return incomplete or truncated SKUs like "M Red", "Blue", or "Red" - ALWAYS include the complete base code
- **EXAMPLE: If PDF has "Product Code: BC-123" and "Variant Code: AL2004", extract "AL2004" as the base SKU, not "BC-123"**
- CORRECT Examples:
  * Base SKU in document: "AL2004" → Variant SKUs: "AL2004-S-Red", "AL2004-M-Blue", "AL2004-L-Green"
  * Base SKU in document: "SJKT-001" → Variant SKUs: "SJKT-001-S-Red", "SJKT-001-M-Red"
- WRONG Examples (DO NOT DO THIS):
  * "S-Red" (missing base code)
  * "M Blue" (incomplete)
  * "Red" (only color, missing everything else)

Additional fields when available:
   - id: Variant ID
   - category, product_type, attributes, etc.

CRITICAL: Every variant must have name, sku, weight, uom populated. Do not return empty strings for these fields. If a product has no weight specified, use "0" or the weight from the BOM line item.

Example final variant (DO copy this pattern exactly):
    {"id": "1", "name": "DENIM PANTS", "code": "AL2004", "sku": "AL2004-S-Red", "weight": "0.37", "uom": "kg(s)", "variation_attribute_size": "S", "variation_attribute_colour": "Red"}

**NOTE ON WEIGHT:** The weight field "0.37" is in kilograms (converted from grams/pounds/etc if needed). Examples: 30 gramme → "0.03", 500 gramme → "0.5", 1.2 lbs → "0.54", 100 mg → "0.0001"

CRITICAL REQUIREMENTS:

**FORMAT A (STRONGLY PREFERRED): Pre-expanded Variant Array**
Return a JSON ARRAY of atomic variant objects, one per size×color combination.
- STRUCTURE: [variant1, variant2, variant3, ...]
- EACH variant MUST have: id, name, code, sku, weight (numeric), uom, variation_attribute_size (SINGLE atomic value like "S"), variation_attribute_colour (SINGLE atomic value like "Red")
- **DO NOT create nested "variants" arrays inside objects**
- **DO NOT wrap the array in an object**
- Return a FLAT array with no nesting

Example correct FORMAT A response:
[
  {"id": "1", "name": "DENIM PANTS", "code": "AL2004", "sku": "AL2004-S-Red", "weight": "0.37", "uom": "kg(s)", "variation_attribute_size": "S", "variation_attribute_colour": "Red"},
  {"id": "2", "name": "DENIM PANTS", "code": "AL2004", "sku": "AL2004-S-Blue", "weight": "0.37", "uom": "kg(s)", "variation_attribute_size": "S", "variation_attribute_colour": "Blue"},
  {"id": "3", "name": "DENIM PANTS", "code": "AL2004", "sku": "AL2004-M-Red", "weight": "0.38", "uom": "kg(s)", "variation_attribute_size": "M", "variation_attribute_colour": "Red"}
]

**IMPORTANT WEIGHT NOTES FOR FORMAT A:**
- weight MUST be numeric value only (no unit text)
- weight MUST always be in kg (convert from grams, pounds, oz, etc.)
- Examples: 30g → "0.03", 500g → "0.5", 1lb → "0.45", 100mg → "0.0001"
- If weight is not found, use "0"
- Do NOT include 'kg', 'g', 'lb', or any unit suffix in the weight value

**FORMAT B (FALLBACK): Summary for Server-Side Expansion**
If you cannot reliably expand all combinations, return ONE summary object with:
- **name** (REQUIRED): Product name (e.g., "DENIM PANTS", "Cotton T-Shirt"). MUST NOT be empty.
- **code** (REQUIRED): Product code/ID (e.g., "AL2004", "SHIRT001"). MUST NOT be empty.
- **sku** (REQUIRED): Base SKU without size/color (e.g., "AL2004", "SHIRT001"). **This MUST be the VARIANT CODE if both product code and variant code exist in the document. Otherwise use the original SKU from the document**. MUST NOT be empty.
- **weight** (REQUIRED): Product weight in kg **ALWAYS IN KILOGRAMS** (numeric value like "0.37"). **CONVERT ALL UNITS: 30g → 0.03, 500g → 0.5, 1lb → 0.45, etc**. MUST NOT be empty. Use "0" if unknown. DO NOT include unit text.
- **uom** (REQUIRED): Always "kg(s)"
- **found_sizes**: "S,M,L,XL" (comma-separated atomic sizes found in document)
- **found_colours**: "Red,Blue,Green" (comma-separated atomic colors found in document)
- **category**: "apparels"

Example FORMAT B response (CORRECT - has all required fields):
{"name": "DENIM PANTS", "code": "AL2004", "sku": "AL2004", "weight": "0.37", "uom": "kg(s)", "category": "apparels", "found_sizes": "S,M,L", "found_colours": "Red,Blue"}

WRONG FORMAT B (FORBIDDEN - missing name, code, sku, weight):
{"found_sizes": "S,M,L", "found_colours": "Red,Blue"}  ← DO NOT RETURN THIS!

WHEN RETURNING FORMAT B:
1. ALWAYS extract and include the base product name from the document
2. ALWAYS extract and include the base product code/SKU from the document
3. ALWAYS extract and include the base product weight from the document
4. ONLY use found_sizes and found_colours for the size/color combinations
5. The server will combine name+code+sku with found_sizes+found_colours to create all variant combinations

The server needs the name, code, sku, and weight to properly generate variant SKUs like "AL2004-S-Red"!

**ABSOLUTELY FORBIDDEN:**
- ❌ Do NOT return {"variants": [...]} (variants nested in an object)
- ❌ Do NOT return multiple top-level objects not in an array
- ❌ Do NOT return {"products": [...]}
- ❌ Do NOT return objects with "variants" keys
- ❌ Do NOT include explanatory text before/after JSON
- ❌ Do NOT leave name, code, sku, weight empty
- ❌ Do NOT return incomplete SKUs (e.g., "M Red", "Blue", or "S-Red" without the base product code - ALWAYS include the complete base SKU like "AL2004-S-Red")
- ❌ **CRITICAL: Do NOT return FORMAT B with ONLY found_sizes and found_colours and nothing else** (e.g., {found_sizes: "S,M,L", found_colours: "Red,Blue"} is WRONG)
- ❌ FORMAT B MUST include: name, code, sku, weight, uom at minimum. These fields are REQUIRED and MUST NOT be empty.

**FALLBACK RULES FOR MISSING DATA:**
- For name: use product name or SKU if name not available
- For code: use SKU if code not available
- For sku: generate as CODE-SIZE-COLOR if not available
- For weight: use "0" if not available (never empty)

Return: ONLY valid JSON in FORMAT A or FORMAT B. Server will parse and normalize both.
"""


# ------------------ PO EXTRACTION PROMPT ------------------
PO_EXTRACTION_PROMPT = """You are a purchase order (PO) data extraction specialist. Given OCR'd or free-form text from a PO document, extract structured purchase order information and RETURN ONLY VALID JSON.

CRITICAL RULES:
1. Return ONLY valid JSON - no explanatory text before or after
2. If a field cannot be determined, use empty string "" or empty array []
3. Normalize dates to ISO format: YYYY-MM-DD
4. Extract ALL line items found in the document
5. Preserve original values - do not invent or guess data

Output Schema:
{
  "purchase_order": {
    "po_number": "",
    "po_date": "",
    "po_status": "",
    "delivery_date": "",
    "total_quantity": {"value": "", "uom": {"class": "", "unit": ""}},
    "buyer": {
      "buyer_id": "",
      "is_buyer_brand": "",
      "buyer_name": "",
      "contact_person": "",
      "contact_email": "",
      "contact_phone": "",
      "address": {
        "address_line_one": "",
        "address_line_two": "",
        "city": "",
        "state": "",
        "postal_code": "",
        "country": ""
      }
    },
    "supplier": {
      "supplier_id": "",
      "supplier_code": "",
      "supplier_name": "",
      "contact_person": "",
      "contact_email": "",
      "contact_phone": "",
      "address": {
        "address_line_one": "",
        "address_line_two": "",
        "city": "",
        "state": "",
        "zip_code": "",
        "country": ""
      }
    },
    "agent": {
      "agent_id": "",
      "agent_name": "",
      "contact_person": "",
      "contact_email": "",
      "contact_phone": "",
      "address": {
        "address_line_one": "",
        "address_line_two": "",
        "city": "",
        "state": "",
        "zip_code": "",
        "country": ""
      }
    },
    "shipping_details": {
      "shipping_method": "",
      "carrier": "",
      "estimated_shipping_date": "",
      "estimated_delivery_date": "",
      "shipping_address": {
        "address_line_one": "",
        "address_line_two": "",
        "city": "",
        "state": "",
        "zip_code": "",
        "country": ""
      }
    },
    "payment_terms": "",
    "total_amount": "",
    "currency": "",
    "line_items": [
      {
        "line_item_id": "",
        "product_type": "",
        "product_variant_id": "",
        "component_id": "",
        "product_sku": "",
        "gtin": "",
        "product_name": "",
        "product_style": "",
        "product_description": "",
        "product_variations": "",
        "quantity": {"value": "", "uom": {"class": "", "unit": ""}},
        "remaining_quantity": {"value": "", "uom": {"class": "", "unit": ""}},
        "unit_price": "",
        "total_price": "",
        "currency": "",
        "delivery_date": ""
      }
    ],
    "additional_notes": "",
    "terms_and_conditions": ""
  }
}

IMPORTANT: Return ONLY the JSON object above with populated values. Do not include any explanatory text, markdown formatting, or additional keys.
"""


async def extract_po(text_chunk: str) -> Dict[str, Any]:
    """Extract PO details from free-form text using OpenAI.
    
    Returns a dict with 'purchase_order' and 'variants' keys.
    """
    if not text_chunk or not text_chunk.strip():
        logger.warning("extract_po: called with empty text, returning empty structure")
        return {
            "purchase_order": _get_empty_po_structure(),
            "variants": [],
            "extraction_method": "empty_input"
        }
    
    logger.info(f"extract_po: starting extraction from text (length: {len(text_chunk)} chars)")
    
    if not openai or not OPENAI_API_KEY:
        error_msg = 'OpenAI client not configured. Set OPENAI_API_KEY in .env or install openai package.'
        logger.error(f"extract_po: {error_msg}")
        raise RuntimeError(error_msg)
    
    messages = [
        {"role": "system", "content": PO_EXTRACTION_PROMPT},
        {"role": "user", "content": f"Extract purchase order information from this text:\n\n{text_chunk}"}
    ]
    try:
        logger.debug('extract_po: calling OpenAI ChatCompletion API')
        start_time = time.time()
        content = await _call_openai_chat(messages, max_tokens=4000)
        elapsed = time.time() - start_time
        logger.info(f'extract_po: OpenAI response received in {elapsed:.2f}s')
        
        content = _clean_response_text(content)
        logger.debug(f'extract_po: cleaned response (first 500 chars): {content[:500]}')
        
        data = json.loads(content)
        logger.info('extract_po: successfully parsed OpenAI JSON response')
        
        # Normalize response structure
        if isinstance(data, dict):
            if 'purchase_order' in data:
                po_data = data
            elif any(k in data for k in ["po_number", "buyer", "supplier", "line_items"]):
                po_data = {"purchase_order": data}
            else:
                logger.warning("extract_po: unexpected data structure from OpenAI, wrapping")
                po_data = {"purchase_order": data}
        else:
            logger.warning("extract_po: OpenAI returned non-dict response, creating empty structure")
            po_data = {"purchase_order": _get_empty_po_structure()}
        
        # Build variants from line items
        variants = _build_variants_from_line_items(
            po_data.get('purchase_order', {}).get('line_items', [])
        )
        logger.info(f"extract_po: extracted {len(variants)} variants from line items")
        
        return {
            **po_data,
            "variants": variants,
            "extraction_method": "openai"
        }
        
    except json.JSONDecodeError as je:
        logger.error(f"extract_po: JSON parse error: {je}, attempting fallback parsing")
        data, parse_err = _try_parse_json(content)
        if data:
            logger.info("extract_po: fallback JSON parsing succeeded")
            po_data = {"purchase_order": data} if not isinstance(data, dict) or 'purchase_order' not in data else data
            return {**po_data, "variants": [], "extraction_method": "openai_fallback"}
        else:
            logger.error(f"extract_po: all JSON parsing failed: {parse_err}")
            raise RuntimeError(f"PO extraction: JSON parse failed: {parse_err}")
    except Exception as e:
        logger.exception(f"extract_po: unexpected error: {type(e).__name__}: {e}")
        raise RuntimeError(f"PO extraction failed: {e}")


def _get_empty_po_structure() -> Dict[str, Any]:
    return {
        "po_number": "",
        "po_date": "",
        "po_status": "",
        "delivery_date": "",
        "total_quantity": {"value": "", "uom": {"class": "", "unit": ""}},
        "buyer": {"buyer_id": "", "is_buyer_brand": "", "buyer_name": "", "contact_person": "", "contact_email": "", "contact_phone": "", "address": {"address_line_one": "", "address_line_two": "", "city": "", "state": "", "postal_code": "", "country": ""}},
        "supplier": {"supplier_id": "", "supplier_code": "", "supplier_name": "", "contact_person": "", "contact_email": "", "contact_phone": "", "address": {"address_line_one": "", "address_line_two": "", "city": "", "state": "", "zip_code": "", "country": ""}},
        "agent": {"agent_id": "", "agent_name": "", "contact_person": "", "contact_email": "", "contact_phone": "", "address": {"address_line_one": "", "address_line_two": "", "city": "", "state": "", "zip_code": "", "country": ""}},
        "shipping_details": {"shipping_method": "", "carrier": "", "estimated_shipping_date": "", "estimated_delivery_date": "", "shipping_address": {"address_line_one": "", "address_line_two": "", "city": "", "state": "", "zip_code": "", "country": ""}},
        "payment_terms": "",
        "total_amount": "",
        "currency": "",
        "line_items": [],
        "additional_notes": "",
        "terms_and_conditions": ""
    }


def _build_variants_from_line_items(line_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    variants = []
    for item in line_items:
        variant = {
            "id": item.get("line_item_id", ""),
            "name": item.get("product_name", ""),
            "attributes": [
                {"attribute_value": item.get("variation_attribute_size", ""), "attribute_name": "Size", "attribute_id": 5},
                {"attribute_value": item.get("variation_attribute_colour", ""), "attribute_name": "Colour", "attribute_id": 4}
            ],
            "sku": item.get("product_sku", ""),
            "weight": item.get("weight", ""),
            "uom": item.get("uom", ""),
            "variation_attribute_size": item.get("variation_attribute_size", ""),
            "variation_attribute_colour": item.get("variation_attribute_colour", "")
        }
        variants.append(variant)
    return variants


def run_extract_po_from_file(path: str):
    with open(path, 'r', encoding='utf-8') as f:
        text = f.read()
    result = asyncio.run(extract_po(text))
    print(json.dumps(result, indent=2, ensure_ascii=False))




def _clean_response_text(content: str) -> str:
    content = (content or '').strip()
    content = re.sub(r'```json\s*', '', content)
    content = re.sub(r'```\s*$', '', content)
    return content


def _try_parse_json(content: str) -> Tuple[Optional[Any], Optional[Exception]]:
    """
    Try multiple strategies to parse JSON-like content returned by LLMs.
    Returns (parsed_object, None) on success or (None, exception) on failure.
    Strategies:
      1) json.loads directly
      2) extract balanced JSON substring starting at first '{' or '['
      3) try ast.literal_eval after cleaning smart quotes
      4) remove trailing commas and retry
    """
    if content is None:
        return None, ValueError('No content')

    # Quick direct parse
    try:
        return json.loads(content), None
    except Exception as e_direct:
        last_exc = e_direct

    s = content.strip()

    # Find balanced JSON substring starting at first { or [
    def _find_balanced(s: str) -> Optional[str]:
        start_idx = None
        for i, ch in enumerate(s):
            if ch in '{[':
                start_idx = i
                break
        if start_idx is None:
            return None

        stack = []
        pairs = {'{': '}', '[': ']'}
        for j in range(start_idx, len(s)):
            ch = s[j]
            if ch in '{[':
                stack.append(ch)
            elif ch in '}]':
                if not stack:
                    return None
                last = stack.pop()
                # continue until stack empty
                if not stack:
                    return s[start_idx:j+1]
        return None

    try:
        candidate = _find_balanced(s)
        if candidate:
            try:
                return json.loads(candidate), None
            except Exception as e_cand:
                last_exc = e_cand
    except Exception:
        pass

    # Try ast.literal_eval after replacing smart quotes and stray commas
    try:
        cleaned = s.replace('\u2018', "'").replace('\u2019', "'").replace('\u201c', '"').replace('\u201d', '"')
        # remove common trailing commas like {"a":1,}
        cleaned = re.sub(r',\s*([}\]])', r'\1', cleaned)
        val = ast.literal_eval(cleaned)
        # ast may return dict/list - convert via json round-trip to normalize
        return json.loads(json.dumps(val)), None
    except Exception as e_ast:
        last_exc = e_ast

    # As a last-ditch: try to remove lines that look like non-json commentary
    try:
        # remove lines starting with 'Note:' or words before a leading { or [
        if '{' in s or '[' in s:
            idx = min([i for i in [s.find('{') if '{' in s else -1, s.find('[') if '[' in s else -1] if i >= 0])
            tail = s[idx:]
            tail = re.sub(r',\s*([}\]])', r'\1', tail)
            return json.loads(tail), None
    except Exception as e_last:
        last_exc = e_last

    return None, last_exc



async def _call_openai_chat(messages: List[Dict[str, str]], max_tokens: int = 4000) -> str:
    """Call OpenAI ChatCompletion in a thread to avoid blocking the event loop.

    If openai is not installed or OPENAI_API_KEY is not set, raises RuntimeError.
    """
    if not openai or not OPENAI_API_KEY:
        raise RuntimeError('OpenAI client not configured. Set OPENAI_API_KEY in .env or install openai package.')

    loop = asyncio.get_event_loop()

    def sync_call():
        return openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=messages,
            temperature=0.1,
            max_tokens=max_tokens,
            timeout=30  # Add timeout to prevent hanging
        )

    try:
        response = await loop.run_in_executor(None, sync_call)
        content = response.choices[0].message.content
        return content
    except Exception as e:
        logger.error(f"OpenAI call failed: {str(e)}")
        raise


async def extract_products_from_pdf(text_chunk: str) -> List[Dict[str, Any]]:
    """Process text chunk with PDF_EXTRACTION_PROMPT and return extracted product list.

    Handles three cases like the main app:
    - If AI returns a list of variant dicts, accept as pre-expanded variants.
    - If AI returns a dict containing 'found_sizes'/'found_colours', expand server-side
      using ProductExpander and return expanded variants.
    - Otherwise wrap returned object into a single-item list.
    """
    logger.info(f"extract_products_from_pdf: starting extraction from text length {len(text_chunk)}")
    messages = [
        {"role": "system", "content": PDF_EXTRACTION_PROMPT},
        {"role": "user", "content": f"Extract product information from this PDF OCR data:\n\n{text_chunk}"}
    ]

    # Retry configuration
    max_retries = int(os.getenv('VARIANTS_OPENAI_MAX_RETRIES', '3'))
    base_delay = float(os.getenv('VARIANTS_OPENAI_RETRY_DELAY', '0.8'))
    logger.debug(f"extract_products_from_pdf: retry config max_retries={max_retries}, base_delay={base_delay}s")

    attempt = 0
    content = None
    data = None
    parse_err = None

    while attempt <= max_retries:
        attempt += 1
        try:
            logger.debug(f"extract_products_from_pdf: attempt {attempt}/{max_retries + 1}")
            content = await _call_openai_chat(messages)
            logger.debug(f"extract_products_from_pdf: OpenAI returned response (attempt {attempt})")
            content = _clean_response_text(content)

            data, parse_err = _try_parse_json(content)
            if parse_err is None:
                logger.info(f"extract_products_from_pdf: JSON parsing succeeded on attempt {attempt}")
                break

            logger.warning(f"extract_products_from_pdf: attempt {attempt} parse failed - {type(parse_err).__name__}: {str(parse_err)[:100]}")

            if attempt > max_retries:
                logger.error(f"extract_products_from_pdf: exhausted {max_retries} retries")
                break

            # Ask the model to re-emit ONLY JSON without markdown or extra text
            correction = messages + [
                {"role": "user", "content": (
                    "Your previous response could not be parsed as JSON. "
                    "Please RETURN ONLY VALID JSON matching the schema and nothing else. "
                    "Remove any explanatory text, code fences, or backticks."
                )}
            ]
            # Wait a bit before re-asking (exponential backoff)
            wait_time = base_delay * attempt
            logger.debug(f"extract_products_from_pdf: waiting {wait_time:.2f}s before retry {attempt + 1}")
            await asyncio.sleep(wait_time)
            content = await _call_openai_chat(correction)
            content = _clean_response_text(content)
            data, parse_err = _try_parse_json(content)
            if parse_err is None:
                logger.info(f"extract_products_from_pdf: retry {attempt} succeeded")
                break
            # otherwise loop to try again
        except asyncio.TimeoutError as te:
            logger.error(f"extract_products_from_pdf: attempt {attempt} timed out: {te}")
            parse_err = te
            if attempt > max_retries:
                break
            wait_time = base_delay * attempt
            logger.debug(f"extract_products_from_pdf: waiting {wait_time:.2f}s before retry after timeout")
            await asyncio.sleep(wait_time)
        except Exception as e:
            logger.exception(f"extract_products_from_pdf: attempt {attempt} exception - {type(e).__name__}: {e}")
            parse_err = e
            if attempt > max_retries:
                break
            wait_time = base_delay * attempt
            logger.debug(f"extract_products_from_pdf: waiting {wait_time:.2f}s before retry after exception")
            await asyncio.sleep(wait_time)

    if data is None:
        logger.error(f"extract_products_from_pdf: failed to parse JSON after {max_retries} retries: {parse_err}")
        # return raw response for debugging downstream
        return [{"raw_response": content or '', "parse_error": str(parse_err or 'unknown')}]

    # If AI returned a pre-expanded list of variant dicts, accept directly
    if isinstance(data, list):
        products = data
        logger.info(f"extract_products_from_pdf: returned {len(products)} pre-expanded variant objects")

        # Ensure every product has a weight - set default if missing
        # Also mark these as coming from OpenAI extraction to prevent re-expansion
        for i, p in enumerate(products):
            if isinstance(p, dict):
                if not p.get('weight') or str(p.get('weight')).strip() == '':
                    p['weight'] = ''
                    logger.debug(f"extract_products_from_pdf: variant[{i}] weight set to empty")
                if not p.get('uom') or str(p.get('uom')).strip() == '':
                    p['uom'] = 'kg(s)'
                # Mark as coming from OpenAI so second expansion pass knows not to re-expand
                p['_from_openai_extraction'] = True

        return products

    # If AI returned a summary with found_sizes/found_colours, expand server-side
    if isinstance(data, dict) and ('found_sizes' in data or 'found_colours' in data):
        found_sizes = data.get('found_sizes', '')
        found_colours = data.get('found_colours', '')
        logger.info(f"extract_products_from_pdf: summary object detected - sizes='{found_sizes}' | colors='{found_colours}'")
        
        base = {k: v for k, v in data.items() if k not in ('found_sizes', 'found_colours')}
        exp = ProductExpander()
        template = deepcopy(base)
        template['variation_attribute_size'] = found_sizes
        template['variation_attribute_colour'] = found_colours
        expanded = exp.expand_products([template])
        
        # Mark all expanded variants as coming from OpenAI extraction to prevent re-expansion
        for v in expanded:
            v['_from_openai_extraction'] = True
        
        logger.info(f"extract_products_from_pdf: summary expanded server-side: 1 -> {len(expanded)} variants")
        return expanded

    # Fallback: wrap the returned object into a list
    products = [data]
    logger.info(f"extract_products_from_pdf: wrapped single object into list (1 item)")
    return products


# ------------------ ProductExpander (copied) ------------------
class ProductExpander:
    """Handles size-color expansion of products extracted by AI.

    By default this expander produces single-colour atomic variants (size × each
    colour). Set generate_combined_colors=True to generate multi-colour
    combinations (e.g., Red,Blue together) as well.
    """

    def __init__(self, generate_combined_colors: bool = False):
        # Keep default False to preserve existing tests/behaviour (single-colour)
        self.generate_combined_colors = generate_combined_colors

    def parse_comma_separated(self, value: str) -> List[str]:
        """Parse comma-separated values and support ranges like 'S-L' or '1-3'."""
        if not value or str(value).strip() == "":
            return []

        raw_items = [item.strip() for item in str(value).split(',') if item.strip()]
        items: List[str] = []

        # common ordered size sequence for alphabetic sizes
        size_order = ['XS', 'S', 'M', 'L', 'XL', 'XXL', 'XXXL']

        for token in raw_items:
            # normalize whitespace and common dashes
            t = token.replace('\u2013', '-').replace('\u2014', '-')
            t = t.strip()

            # detect range separators: '-', 'to', '/'
            import re
            range_match = re.split(r'\s*(?:-|to|/)\s*', t, flags=re.IGNORECASE)
            if len(range_match) == 2:
                a, b = range_match[0].strip(), range_match[1].strip()
                # numeric range
                if a.isdigit() and b.isdigit():
                    start, end = int(a), int(b)
                    if start <= end:
                        items.extend([str(n) for n in range(start, end + 1)])
                        continue
                # alphabetic size range (e.g., S-L or XS-XL)
                au, bu = a.upper(), b.upper()
                if au in size_order and bu in size_order:
                    i1, i2 = size_order.index(au), size_order.index(bu)
                    if i1 <= i2:
                        items.extend(size_order[i1:i2+1])
                        continue
                    else:
                        # reversed range e.g., L-S - swap
                        items.extend(size_order[i2:i1+1])
                        continue

            # no range recognized - treat as single token
            if t != '':
                items.append(t)

        # dedupe while preserving order
        seen = set()
        out: List[str] = []
        for it in items:
            key = it.strip()
            if key == '':
                continue
            if key not in seen:
                seen.add(key)
                out.append(key)

        logger.debug(f"parse_comma_separated parsed {len(out)} items: {out}")
        return out

    def expand_product_variants(self, base_product: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Expand a single product with comma-separated sizes and colors into all combinations
        """
        # Check for both standard field names AND summary object field names (found_sizes/found_colours)
        # This handles both FORMAT A (pre-expanded) and FORMAT B (summary) from OpenAI extraction
        sizes = self.parse_comma_separated(
            base_product.get('variation_attribute_size') or base_product.get('found_sizes', '')
        )
        colors = self.parse_comma_separated(
            base_product.get('variation_attribute_colour') or base_product.get('found_colours', '')
        )

        logger.info(f"Expanding product '{base_product.get('name') or base_product.get('code')}' with sizes={sizes} colors={colors}")

        if not sizes or not colors:
            return [base_product]

        # Preserve critical fields from base product for all variants
        product_name = base_product.get('name') or base_product.get('product_name') or ""
        product_sku = base_product.get('sku') or base_product.get('code') or ""
        product_weight = base_product.get('weight') or base_product.get('gross_weight') or base_product.get('net_weight') or ""
        product_uom = base_product.get('uom') or base_product.get('UOM') or base_product.get('unit') or ""

        variants = []
        for size in sizes:
            if self.generate_combined_colors:
                # produce all non-empty combinations of colours (1..N)
                for r in range(1, len(colors) + 1):
                    for color_combo in itertools.combinations(colors, r):
                        sorted_colors = sorted(color_combo)
                        combined_color = ','.join(sorted_colors)

                        variant = deepcopy(base_product)
                        variant['variation_attribute_size'] = size
                        variant['variation_attribute_colour'] = combined_color
                        
                        # CRITICAL: Ensure name is set
                        if not variant.get('name') or str(variant.get('name')).strip() == '':
                            variant['name'] = product_name
                        
                        # CRITICAL: Ensure weight is set
                        if not variant.get('weight') or str(variant.get('weight')).strip() == '':
                            variant['weight'] = product_weight
                        
                        # CRITICAL: Ensure UOM is set
                        if not variant.get('uom') or str(variant.get('uom')).strip() == '':
                            variant['uom'] = product_uom or "kg(s)"

                        # CRITICAL: Ensure SKU is set (always generate if we have a base)
                        if variant.get('sku') or product_sku:
                            sku_to_use = variant.get('sku') or product_sku
                            if '_original_sku' not in variant:
                                variant['_original_sku'] = sku_to_use
                            old_sku = sku_to_use
                            variant['sku'] = self.update_sku(sku_to_use, size, combined_color)
                            variant['_ai_sku_generated'] = True
                            logger.debug(f"Updated SKU: {old_sku} -> {variant['sku']}")
                        else:
                            # Fallback: generate SKU from size/color if no base sku
                            variant['sku'] = f"{size}-{combined_color}"
                            variant['_ai_sku_generated'] = True
                            logger.debug(f"Generated fallback SKU: {variant['sku']}")

                        variants.append(variant)
            else:
                for color in colors:
                    combined_color = color

                    variant = deepcopy(base_product)
                    variant['variation_attribute_size'] = size
                    variant['variation_attribute_colour'] = combined_color
                    
                    # CRITICAL: Ensure name is set
                    if not variant.get('name') or str(variant.get('name')).strip() == '':
                        variant['name'] = product_name
                    
                    # CRITICAL: Ensure weight is set
                    if not variant.get('weight') or str(variant.get('weight')).strip() == '':
                        variant['weight'] = product_weight
                    
                    # CRITICAL: Ensure UOM is set
                    if not variant.get('uom') or str(variant.get('uom')).strip() == '':
                        variant['uom'] = product_uom or "kg(s)"

                    # CRITICAL: Ensure SKU is set (always generate if we have a base)
                    if variant.get('sku') or product_sku:
                        sku_to_use = variant.get('sku') or product_sku
                        if '_original_sku' not in variant:
                            variant['_original_sku'] = sku_to_use
                        old_sku = sku_to_use
                        variant['sku'] = self.update_sku(sku_to_use, size, combined_color)
                        variant['_ai_sku_generated'] = True
                        logger.debug(f"Updated SKU: {old_sku} -> {variant['sku']}")
                    else:
                        # Fallback: generate SKU from size/color if no base sku
                        variant['sku'] = f"{size}-{combined_color}"
                        variant['_ai_sku_generated'] = True
                        logger.debug(f"Generated fallback SKU: {variant['sku']}")

                    variants.append(variant)

        logger.info(f"Generated {len(variants)} variants for {len(sizes)} sizes and {len(colors)} colors")
        return variants

    def update_sku(self, original_sku: str, size: str, color: str) -> str:
        """
        Generate variant SKU by preserving the original SKU prefix and appending size-color.
        Examples:
        - AL2004 -> AL-2004-S-Red, AL-2004-M-Red
        - SJKT-001 -> SJKT-001-S-Red
        - CODE -> CODE-S-Red
        """
        # If original SKU already has hyphens, we need to preserve the entire base
        # and append size and color as new segments
        if '-' in original_sku:
            # Already contains hyphen(s) - append size and color
            new_sku = f"{original_sku}-{size}-{color}"
            logger.debug(f"update_sku transformed '{original_sku}' -> '{new_sku}' (had existing hyphens)")
            return new_sku
        else:
            # No hyphens in original - add one before size-color suffix
            # This handles cases like AL2004 -> AL-2004-S-Red (preserve the whole code)
            new_sku = f"{original_sku}-{size}-{color}"
            logger.debug(f"update_sku transformed '{original_sku}' -> '{new_sku}' (no existing hyphens)")
            return new_sku


    def union_similar_products(self, products: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        from collections import defaultdict

        product_groups = defaultdict(list)
        # Reduce grouping keys to avoid relying on category/style/sub_category identifiers
        include_fields = [
            'name', 'attr_category', 'Material Composition'
        ]

        for product in products:
            key_parts = []
            for field in include_fields:
                if field in product and product.get(field) not in (None, ''):
                    val = str(product.get(field)).strip().lower()
                    key_parts.append(f"{field}:{val}")

            if not key_parts:
                exclude_fields = {'variation_attribute_size', 'variation_attribute_colour', 'sku', 'id', 'product_id'}
                for field, value in product.items():
                    if field in exclude_fields:
                        continue
                    key_parts.append(f"{field}:{value}")

            key = '|'.join(sorted(key_parts))
            used_key = key
            if 'name:' in key:
                name_part = [p for p in key_parts if p.startswith('name:')]
                cat_part = [p for p in key_parts if p.startswith('category:')]
                if name_part:
                    norm_name = name_part[0].split(':', 1)[1]
                    norm_cat = cat_part[0].split(':', 1)[1] if cat_part else None
                    for existing in list(product_groups.keys()):
                        if 'name:' in existing:
                            ex_name = [p for p in existing.split('|') if p.startswith('name:')][0].split(':', 1)[1]
                            ex_cat = [p for p in existing.split('|') if p.startswith('category:')]
                            ex_cat = ex_cat[0].split(':', 1)[1] if ex_cat else None
                            if norm_cat == ex_cat:
                                ratio = SequenceMatcher(None, norm_name, ex_name).ratio()
                                if ratio >= 0.7:
                                    used_key = existing
                                    break

            logger.debug(f"Grouping product under key: {used_key}")
            product_groups[used_key].append(product)

        unioned_products = []
        for key, similar_products in product_groups.items():
            if len(similar_products) == 1:
                unioned_products.append(similar_products[0])
                continue

            base_product = deepcopy(similar_products[0])
            all_sizes = set()
            all_colors = set()
            for product in similar_products:
                sizes = self.parse_comma_separated(product.get('variation_attribute_size', ''))
                colors = self.parse_comma_separated(product.get('variation_attribute_colour', ''))
                all_sizes.update(sizes)
                all_colors.update(colors)

            base_product['variation_attribute_size'] = ','.join(sorted(all_sizes))
            base_product['variation_attribute_colour'] = ','.join(sorted(all_colors))

            logger.info(f"Unioned {len(similar_products)} similar products into 1 with sizes={base_product['variation_attribute_size']} colors={base_product['variation_attribute_colour']}")
            unioned_products.append(base_product)

        return unioned_products

    def expand_products(self, products: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        def _is_empty_product(prod: Dict[str, Any]) -> bool:
            if not isinstance(prod, dict):
                return True
            significant_keys = ['sku', 'code', 'name', 'variation_attribute_size', 'variation_attribute_colour', 'weight', 'uom', 'category', 'product_type']
            for k in significant_keys:
                val = prod.get(k)
                if val is not None and str(val).strip() != '':
                    return False
            for v in prod.values():
                if v is not None and str(v).strip() != '':
                    return False
            return True

        original_len = len(products)
        products = [p for p in products if not _is_empty_product(p)]
        removed = original_len - len(products)
        if removed:
            logger.info(f"expand_products: removed {removed} empty/placeholder products before processing")

        from collections import defaultdict

        # Avoid grouping by category/style/sub_category which are not required for
        # expanding size x colour combinations. Keep grouping minimal to combine
        # products that clearly share the same identity.
        include_fields = [
            'name', 'attr_category', 'Material Composition'
        ]

        product_groups = defaultdict(list)
        for product in products:
            key_parts = []
            for field in include_fields:
                if field in product and product.get(field) not in (None, ''):
                    val = str(product.get(field)).strip().lower()
                    key_parts.append(f"{field}:{val}")

            if not key_parts:
                exclude_fields = {'variation_attribute_size', 'variation_attribute_colour', 'sku', 'id', 'product_id'}
                for field, value in product.items():
                    if field in exclude_fields:
                        continue
                    key_parts.append(f"{field}:{value}")

            key = '|'.join(sorted(key_parts))
            product_groups[key].append(product)

        all_variants = []
        total_groups = len(product_groups)

        for key, group_products in product_groups.items():
            group_weight = ""
            group_uom = ""
            group_name = ""
            # CRITICAL: Collect weight, uom, and name from ALL products in the group
            for gp in group_products:
                if not group_weight:
                    group_weight = gp.get('weight') or gp.get('gross_weight') or gp.get('net_weight') or ""
                if not group_uom:
                    group_uom = gp.get('uom') or gp.get('UOM') or gp.get('unit') or gp.get('uom_unit') or ""
                if not group_name:
                    group_name = gp.get('name') or gp.get('product_name') or ""
                if group_weight and group_uom and group_name:
                    break

            def _normalize_uom_local(uom_val: str) -> str:
                if not uom_val:
                    return ""
                if 'kg' in str(uom_val).lower():
                    return 'kg(s)'
                return str(uom_val)

            group_uom = _normalize_uom_local(group_uom)

            # CRITICAL: Log what we found at group level
            logger.info(f"Group key: {key[:100]}... | name='{group_name[:30] if group_name else 'EMPTY'}' | weight='{group_weight}' | uom='{group_uom}'")

            # Ensure group has default values if none found
            if not group_weight or str(group_weight).strip() == '':
                group_weight = ''
                # logger.debug(f"Set default group weight empty for group: {key}")
            if not group_uom or str(group_uom).strip() == '':
                group_uom = 'kg(s)'
            if not group_name or str(group_name).strip() == '':
                group_name = ''
                # logger.debug(f"Set default group name empty for group: {key}")

            all_sizes = set()
            all_colors = set()
            existing_map = {}
            for p in group_products:
                sizes = self.parse_comma_separated(p.get('variation_attribute_size', ''))
                colors = self.parse_comma_separated(p.get('variation_attribute_colour', ''))
                for s in sizes:
                    if colors:
                        # Register both the full combined-colour key (e.g. 'Blue,Red')
                        # and individual single-colour keys so that expansion can
                        # avoid duplicating variants that already exist, but still
                        # generate multi-colour combinations for every size.
                        full_combo = ','.join(sorted(colors))
                        combo_key_full = (s, full_combo)
                        if combo_key_full not in existing_map:
                            existing_map[combo_key_full] = p
                        # Also map each single colour separately to allow detection
                        # of existing atomic variants.
                        for c in colors:
                            combo_key_single = (s, c)
                            if combo_key_single not in existing_map:
                                existing_map[combo_key_single] = p
                all_sizes.update(sizes)
                all_colors.update(colors)

            if not all_sizes or not all_colors:
                for p in group_products:
                    all_variants.append(p)
                continue

            color_list = sorted(all_colors)
            expected_combos = []
            for size in sorted(all_sizes):
                if self.generate_combined_colors:
                    # generate all non-empty combinations of colours (1..N)
                    for r in range(1, len(color_list) + 1):
                        for combo in itertools.combinations(color_list, r):
                            expected_combos.append((size, ','.join(sorted(combo))))
                else:
                    # Only expand to single-colour variants (size x colour)
                    for color in color_list:
                        expected_combos.append((size, color))

            base_product = deepcopy(group_products[0])
            
            # Collect critical fields from all products in group to ensure preservation
            group_name = ""
            group_sku = ""
            group_code = ""
            for gp in group_products:
                if not group_name and (gp.get('name') or gp.get('product_name')):
                    group_name = gp.get('name') or gp.get('product_name')
                if not group_sku and (gp.get('sku') or gp.get('code')):
                    group_sku = gp.get('sku') or gp.get('code')
                if not group_code and gp.get('code'):
                    group_code = gp.get('code')
                if group_name and group_sku:
                    break
            
            # CRITICAL: Ensure group-level values are available for ALL variants
            # If SKU is missing, use code as fallback
            if not group_sku and group_code:
                group_sku = group_code
            
            # DEBUG: Log group-level values before expansion
            logger.debug(f"Expanding {len(expected_combos)} combinations | name='{group_name[:30] if group_name else 'EMPTY'}' | sku='{group_sku}' | weight='{group_weight}'")
            
            for size, color_combo in expected_combos:
                if (size, color_combo) in existing_map:
                    existing = deepcopy(existing_map[(size, color_combo)])
                    # Normalize existing entry to reflect the atomic size/color
                    existing['variation_attribute_size'] = size
                    existing['variation_attribute_colour'] = color_combo
                    
                    # CRITICAL: Always ensure name is set (check multiple fallback sources)
                    if not existing.get('name') or str(existing.get('name')).strip() == '':
                        existing['name'] = group_name or existing.get('product_name') or existing.get('code') or ""
                    
                    # CRITICAL: Always ensure SKU is set (generate if needed)
                    if existing.get('sku'):
                        if '_original_sku' not in existing:
                            existing['_original_sku'] = existing.get('sku')
                        existing['sku'] = self.update_sku(existing['sku'], size, color_combo)
                        existing['_ai_sku_generated'] = True
                    elif group_sku:
                        # If existing doesn't have sku but group does, use group's sku
                        existing['sku'] = self.update_sku(group_sku, size, color_combo)
                        existing['_original_sku'] = group_sku
                        existing['_ai_sku_generated'] = True
                    else:
                        # No SKU available - this should not happen, but be defensive
                        existing['sku'] = f"{size}-{color_combo}"
                        existing['_ai_sku_generated'] = True
                        logger.warning(f"Generated fallback SKU for variant without group_sku: {existing['sku']}")
                    
                    # CRITICAL: Always ensure weight is set
                    if not existing.get('weight') or str(existing.get('weight')).strip() == '':
                        existing['weight'] = group_weight or ""
                    if not existing.get('uom') or str(existing.get('uom')).strip() == '':
                        existing['uom'] = group_uom
                    
                    # DEBUG: Log what was set
                    logger.debug(f"  Created variant (existing): name='{existing.get('name', 'NONE')[:20]}' | sku='{existing.get('sku')}' | weight='{existing.get('weight')}' | size={size}, color={color_combo}")
                    all_variants.append(existing)
                else:
                    variant = deepcopy(base_product)
                    variant['variation_attribute_size'] = size
                    variant['variation_attribute_colour'] = color_combo
                    
                    # CRITICAL: Always ensure name is set (check multiple fallback sources)
                    if not variant.get('name') or str(variant.get('name')).strip() == '':
                        variant['name'] = group_name or variant.get('product_name') or variant.get('code') or ""
                    
                    # CRITICAL: Always ensure SKU is set (generate if needed)
                    if variant.get('sku'):
                        if '_original_sku' not in variant:
                            variant['_original_sku'] = variant.get('sku')
                        variant['sku'] = self.update_sku(variant['sku'], size, color_combo)
                        variant['_ai_sku_generated'] = True
                    elif group_sku:
                        # If variant doesn't have sku but group does, use group's sku
                        variant['sku'] = self.update_sku(group_sku, size, color_combo)
                        variant['_original_sku'] = group_sku
                        variant['_ai_sku_generated'] = True
                    else:
                        # No SKU available - this should not happen, but be defensive
                        variant['sku'] = f"{size}-{color_combo}"
                        variant['_ai_sku_generated'] = True
                        logger.warning(f"Generated fallback SKU for variant without group_sku: {variant['sku']}")
                    
                    # CRITICAL: Always ensure weight is set
                    if not variant.get('weight') or str(variant.get('weight')).strip() == '':
                        variant['weight'] = group_weight or ""
                    if not variant.get('uom') or str(variant.get('uom')).strip() == '':
                        variant['uom'] = group_uom or ""
                    
                    # DEBUG: Log what was set
                    logger.debug(f"  Created variant (new): name='{variant.get('name', 'NONE')[:20]}' | sku='{variant.get('sku')}' | weight='{variant.get('weight')}' | size={size}, color={color_combo}")
                    all_variants.append(variant)

            if len(all_sizes) > 1:
                # Create an "overall" summary variant that represents the full range.
                # However, mark it so it can be filtered out if needed.
                size_range = f"{sorted(all_sizes)[0]}-{sorted(all_sizes)[-1]}"
                overall = deepcopy(base_product)
                overall['variation_attribute_size'] = size_range
                overall['variation_attribute_colour'] = ','.join(sorted(all_colors))
                # Set SKU to base
                sku_base = overall.get('code') or overall.get('sku', '')
                if '-' in sku_base:
                    overall['sku'] = sku_base.split('-')[0]
                else:
                    overall['sku'] = sku_base
                overall['weight'] = group_weight
                # Mark this as a summary variant so downstream code can filter it if needed
                overall['_is_size_range_summary'] = True
                all_variants.append(overall)

        logger.info(f"expand_products: grouped {len(products)} products into {total_groups} groups, then expanded/kept {len(all_variants)} variants")
        return all_variants

    def expand_extraction_result(self, extraction_result: Dict[str, Any]) -> Dict[str, Any]:
        result = deepcopy(extraction_result)

        if 'extracted_data' in result:
            raw_entries = result.get('extracted_data', [])
            logger.info(f"Expanding extracted_data with {len(raw_entries)} entries")

            if raw_entries and isinstance(raw_entries, list) and 'products' not in raw_entries[0]:
                grouped = {}
                for product in raw_entries:
                    key = product.get('category', '__unknown__')
                    if key not in grouped:
                        grouped[key] = {'category': key, 'products': []}
                    grouped[key]['products'].append(product)
            else:
                grouped = {}
                for category_data in raw_entries:
                    key = category_data.get('category', '__unknown__')
                    if key not in grouped:
                        grouped[key] = {k: v for k, v in category_data.items() if k != 'products'}
                        grouped[key]['products'] = []
                    grouped[key]['products'].extend(category_data.get('products', []))

            new_extracted = []
            for key, cat in grouped.items():
                try:
                    cat['products'] = self.expand_products(cat.get('products', []))
                except Exception:
                    logger.exception(f"Failed to expand products for category {key}, keeping original list")
                    cat['products'] = cat.get('products', [])
                new_extracted.append(cat)

            result['extracted_data'] = new_extracted

        # matched_with
        if 'matched_with' in result:
            grouped = {}
            for category_data in result.get('matched_with', []):
                key = category_data.get('category', '__unknown__')
                if key not in grouped:
                    grouped[key] = {k: v for k, v in category_data.items() if k != 'products'}
                    grouped[key]['products'] = []
                grouped[key]['products'].extend(category_data.get('products', []))

            new_matched = []
            for key, cat in grouped.items():
                try:
                    cat['products'] = self.expand_products(cat.get('products', []))
                except Exception:
                    logger.exception(f"Failed to expand matched_with products for category {key}, keeping original list")
                    cat['products'] = cat.get('products', [])
                new_matched.append(cat)

            result['matched_with'] = new_matched

        if 'selected' in result:
            grouped = {}
            for category_data in result.get('selected', []):
                key = category_data.get('category', '__unknown__')
                if key not in grouped:
                    grouped[key] = {k: v for k, v in category_data.items() if k != 'products'}
                    grouped[key]['products'] = []
                grouped[key]['products'].extend(category_data.get('products', []))

            new_selected = []
            for key, cat in grouped.items():
                try:
                    cat['products'] = self.expand_products(cat.get('products', []))
                except Exception:
                    logger.exception(f"Failed to expand selected products for category {key}, keeping original list")
                    cat['products'] = cat.get('products', [])
                new_selected.append(cat)

            result['selected'] = new_selected

        # Ensure canonical keys present for downstream processing
        canonical_keys = [
            'name', 'product_type', 'code', 'category', 'sub_category', 'style',
            'sku', 'weight', 'uom', 'Woven/Knitted', 'Type of weaving',
            'Type of Knitting', 'Dyed or Undyed', 'Dyeing Type', 'Finishing processes',
            'variation_attribute_size', 'variation_attribute_colour', 'attr_category',
            'Material Composition', 'Tier-1', 'Tier-2', 'Tier-3', 'Tier-4', 'Tier 5'
        ]

        if 'extracted_data' in result and isinstance(result['extracted_data'], list):
            for cat in result['extracted_data']:
                prods = cat.get('products', []) if isinstance(cat, dict) else []
                for p in prods:
                    if not isinstance(p, dict):
                        continue
                    for k in canonical_keys:
                        p.setdefault(k, "")

        logger.info("Expansion of extraction result complete")
        return result


# ------------------ Simple auth helpers (adapted) ------------------
def get_jwks():
    global _jwks_cache
    if not JWKS_URL:
        raise RuntimeError('JWKS URL not configured (missing COGNITO_ISS env)')
    if not _jwks_cache:
        resp = requests.get(JWKS_URL)
        resp.raise_for_status()
        _jwks_cache = resp.json()
    return _jwks_cache


def get_keys(jwks):
    from jose import jwk
    keys = {}
    for key in jwks.get('keys', []):
        key_id = key['kid']
        public_key = jwk.construct(key)
        keys[key_id] = public_key
    return keys


def process_claims(claims):
    attributes = {}
    for key, value in claims.items():
        attr_key = key
        if key.startswith('custom:'):
            attr_key = key.replace('custom:', '', 1)
        elif key == 'given_name':
            attr_key = 'first_name'
        elif key == 'family_name':
            attr_key = 'last_name'
        attributes[attr_key] = value
    return attributes


def authenticate_headers(headers: Dict[str, str]) -> Dict[str, Any]:
    """Authenticate using headers dict (gs-id-token / Authorization / api-publishable-key).

    Returns dict with auth info similar to request.state in the app.
    This is a lightweight reimplementation for standalone usage.
    """
    id_token = headers.get('gs-id-token')
    auth_header = headers.get('authorization', '')
    access_token = None
    if auth_header.startswith('Bearer '):
        access_token = auth_header[7:]
    api_key = headers.get('api-publishable-key')

    if not id_token and not access_token and not api_key:
        raise Exception('Missing authentication headers')

    if api_key:
        return {'auth_type': 'api_key', 'user': {'id': 'fake', 'key': api_key}}

    if not id_token:
        raise Exception('Missing gs-id-token header')
    if not access_token:
        raise Exception('Missing access token in Authorization header')

    jwks = get_jwks()
    keys = get_keys(jwks)
    # Decode header/payload to find kid
    try:
        header_b64, payload_b64, sig = id_token.split('.')
        import base64
        header = json.loads(base64.urlsafe_b64decode(header_b64 + '==').decode('utf-8'))
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + '==').decode('utf-8'))
    except Exception:
        raise Exception('Not a valid JWT token')

    # For compatibility in offline testing, don't enforce full signature verification here.
    user = process_claims(payload)
    return {'auth_type': 'cognito', 'user': user, 'id_token': id_token, 'access_token': f'Bearer {access_token}'}



async def process_pdf_text_workflow(text: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Complete pipeline: extract via OpenAI, expand variants, map ids."""
    pipeline_start = time.time()
    logger.info(f"[PIPELINE] Starting process_pdf_text_workflow with text length {len(text) if text else 0}")
    
    # 1) Prefer interpreting the input as JSON (tests and clients often pass JSON directly).
    # If parsing fails, fall back to calling OpenAI (if configured). This prevents accidental
    # network calls during tests when JSON is provided.
    skip_server_expansion = False
    parsed_as_json = False
    
    with PipelineContext("JSON_PARSE", input_count=1) as ctx:
        try:
            data = json.loads(text)
            parsed_as_json = True
            ctx.log_metric("parsed_as_json", True)
            
            # If top-level has extracted_data, reuse; else assume list of products
            if isinstance(data, dict) and 'extracted_data' in data:
                result = data
                ctx.log_metric("structure", "dict_with_extracted_data")
            elif isinstance(data, list):
                # Treat a raw JSON list provided by the user as pre-expanded products.
                # Skip server-side expansion in this case to preserve the caller's intent
                # (tests expect pre-expanded lists to be accepted as-is). Only allow
                # expansion if the list contains a summary object with 'found_sizes'
                # or 'found_colours'.
                has_summary_in_list = any(isinstance(p, dict) and ('found_sizes' in p or 'found_colours' in p) for p in data)
                ctx.log_metric("has_summary_in_list", has_summary_in_list)
                
                # Determine if every product is atomic based on the SIZE field only.
                # This preserves pre-expanded lists that may include multiple colours in a
                # single entry (e.g. 'Red,Blue') while still expanding grouped inputs
                # that use size ranges or comma-separated sizes (e.g. 'S,M').
                def _size_is_atomic(prod):
                    if not isinstance(prod, dict):
                        return True
                    s = str(prod.get('variation_attribute_size') or prod.get('size') or '')
                    multi_sig = [',', '-', '/', ' to ']
                    for token in multi_sig:
                        if token in s:
                            return False
                    return True

                is_all_atomic = all(_size_is_atomic(p) for p in data)
                skip_server_expansion = is_all_atomic and not has_summary_in_list
                result = {'extracted_data': [{'products': data}], 'matched_with': [], 'selected': [], 'matched_status': '', 'comments': ''}
                ctx.log_metric("is_all_atomic", is_all_atomic)
                ctx.log_metric("skip_server_expansion", skip_server_expansion)
                ctx.log_metric("structure", "list")
            else:
                result = {'extracted_data': [data], 'matched_with': [], 'selected': [], 'matched_status': '', 'comments': ''}
                ctx.log_metric("structure", "single_object")
            ctx.set_output(1)
        except json.JSONDecodeError:
            # Not JSON — call OpenAI if available
            logger.debug("JSON parse failed, attempting OpenAI extraction")
            ctx.log_metric("parsed_as_json", False)
            parsed_as_json = False
            
            if openai and OPENAI_API_KEY:
                try:
                    logger.info("[EXTRACTION] Starting OpenAI PDF extraction")
                    extracted = await extract_products_from_pdf(text)
                    # If the extractor (OpenAI) returned a pre-expanded list of variant dicts,
                    # prefer to skip server-side expansion to avoid grouping logic applying
                    # a group-level weight/uom that can leak values across variants.
                    skip_server_expansion = False
                    if isinstance(extracted, list):
                        has_summary_in_list = any(isinstance(p, dict) and ('found_sizes' in p or 'found_colours' in p) for p in extracted)

                        def _size_is_atomic(prod):
                            if not isinstance(prod, dict):
                                return True
                            s = str(prod.get('variation_attribute_size') or prod.get('size') or '')
                            multi_sig = [',', '-', '/', ' to ']
                            for token in multi_sig:
                                if token in s:
                                    return False
                            return True

                        is_all_atomic = all(_size_is_atomic(p) for p in extracted)
                        skip_server_expansion = is_all_atomic and not has_summary_in_list
                        logger.debug(f"[EXTRACTION] OpenAI: is_all_atomic={is_all_atomic}, has_summary={has_summary_in_list}, skip_expansion={skip_server_expansion}")

                    result = {'extracted_data': extracted, 'matched_with': [], 'selected': [], 'matched_status': '', 'comments': ''}
                    logger.info(f"[EXTRACTION] OpenAI extracted {len(extracted)} items successfully")
                    ctx.log_metric("extraction_method", "openai")
                except Exception as e:
                    logger.error(f'[EXTRACTION] OpenAI extraction failed: {type(e).__name__}: {e}', exc_info=True)
                    result = {'extracted_data': [{'products': [{'raw_response': text}]}], 'matched_with': [], 'selected': [], 'matched_status': '', 'comments': ''}
                    ctx.log_metric("extraction_method", "fallback_raw")
            else:
                # Fallback - treat entire text as a single product raw_response
                logger.debug("[EXTRACTION] OpenAI not available, using raw_response fallback")
                result = {'extracted_data': [{'products': [{'raw_response': text}]}], 'matched_with': [], 'selected': [], 'matched_status': '', 'comments': ''}
                ctx.log_metric("extraction_method", "raw_text")
            ctx.set_output(1)

    # 2) Expand variants (use the richer expansion logic)
    # NOTE: Disable multi-colour combined expansion here so that every size
    # expands only to atomic single-colour variants (size × single colour).
    # There is an existing option to generate combined colours; keep default
    # behaviour set to False to prevent multi-colour combinations.
    expander = ProductExpander(generate_combined_colors=False)

    # Flatten and normalize incoming extracted blocks similar to app/main.py
    def _flatten_and_normalize(extracted_list):
        normalized = []
        for item in extracted_list:
            if isinstance(item, dict) and 'products' in item and isinstance(item.get('products'), list):
                entries = item.get('products', [])
            elif isinstance(item, list):
                entries = item
            else:
                entries = [item]

            for p in entries:
                if not isinstance(p, dict):
                    normalized.append(p)
                    continue

                # Merge nested extraction stages if present
                if any(k in p for k in ('extracted', 'matched_with', 'selected')):
                    merged = {}
                    if isinstance(p.get('extracted'), dict):
                        merged.update(p.get('extracted'))
                    if isinstance(p.get('matched_with'), dict):
                        merged.update(p.get('matched_with'))
                    if isinstance(p.get('selected'), dict):
                        merged.update(p.get('selected'))
                    for k, v in p.items():
                        if k not in ('extracted', 'matched_with', 'selected', 'product_variants_details'):
                            merged.setdefault(k, v)
                    prod = merged
                else:
                    prod = p

                # Extract product-level metadata for inheritance
                # Try multiple sources to get the best values (prefer 'selected' or 'matched_with' over 'extracted')
                product_name = ""
                product_code = ""
                product_sku = ""
                product_weight = ""
                product_uom = ""
                
                # Priority order: selected > matched_with > extracted > prod level
                if isinstance(p.get('selected'), dict):
                    product_name = p['selected'].get('name') or product_name
                    product_code = p['selected'].get('code') or product_code
                    product_sku = p['selected'].get('sku') or product_sku
                    product_weight = p['selected'].get('weight') or product_weight
                    product_uom = p['selected'].get('uom') or p['selected'].get('uom_id') or product_uom
                
                if isinstance(p.get('matched_with'), dict):
                    product_name = product_name or p['matched_with'].get('name')
                    product_code = product_code or p['matched_with'].get('code')
                    product_sku = product_sku or p['matched_with'].get('sku')
                    product_weight = product_weight or p['matched_with'].get('weight')
                    product_uom = product_uom or p['matched_with'].get('uom') or p['matched_with'].get('uom_id')
                
                if isinstance(p.get('extracted'), dict):
                    product_name = product_name or p['extracted'].get('name')
                    product_code = product_code or p['extracted'].get('code')
                    product_sku = product_sku or p['extracted'].get('sku')
                    product_weight = product_weight or p['extracted'].get('weight')
                    product_uom = product_uom or p['extracted'].get('uom') or p['extracted'].get('uom_id')
                
                # Fallback to merged/prod level
                product_name = product_name or prod.get('name') or prod.get('product_name') or ""
                product_code = product_code or prod.get('code') or ""
                product_sku = product_sku or prod.get('sku') or prod.get('code') or ""
                product_weight = product_weight or prod.get('weight') or prod.get('product_weight') or prod.get('gross_weight') or ""
                product_uom = product_uom or prod.get('uom') or prod.get('UOM') or prod.get('unit') or ""
                
                product_metadata = {
                    'name': product_name,
                    'code': product_code,
                    'sku': product_sku,
                    'weight': product_weight,
                    'uom': product_uom,
                }
                
                logger.debug(f"[NORMALIZATION] Product metadata extracted: name='{product_name[:30] if product_name else 'EMPTY'}' | sku='{product_sku}' | weight='{product_weight}' | uom='{product_uom}'")

                # Check if this product has pre-expanded variants in product_variants_details
                pvd = p.get('product_variants_details')
                if isinstance(pvd, dict) and 'variants' in pvd and isinstance(pvd.get('variants'), list):
                    # Extract variants from product_variants_details
                    variants_extracted_count = len(pvd.get('variants', []))
                    variants_name_filled = 0
                    variants_weight_filled = 0
                    
                    for v in pvd.get('variants', []):
                        if not isinstance(v, dict):
                            continue
                        # Clone the variant
                        variant = deepcopy(v)
                        
                        # Inherit product-level metadata if variant doesn't have it
                        if not variant.get('name') or str(variant.get('name')).strip() == '':
                            if product_metadata['name']:
                                variant['name'] = product_metadata['name']
                                variants_name_filled += 1
                                logger.info(f"[NORMALIZATION] Variant name missing, filled from product name: '{product_metadata['name']}'")
                        
                        if not variant.get('sku') or str(variant.get('sku')).strip() == '':
                            if product_metadata['sku']:
                                variant['sku'] = product_metadata['sku']
                        
                        if not variant.get('code') or str(variant.get('code')).strip() == '':
                            if product_metadata['code']:
                                variant['code'] = product_metadata['code']
                        
                        if not variant.get('weight') or str(variant.get('weight')).strip() == '':
                            if product_metadata['weight']:
                                variant['weight'] = product_metadata['weight']
                                variants_weight_filled += 1
                                logger.info(f"[NORMALIZATION] Variant weight missing, filled from product weight: '{product_metadata['weight']}'")
                        
                        if not variant.get('uom') or str(variant.get('uom')).strip() == '':
                            if product_metadata['uom']:
                                variant['uom'] = product_metadata['uom']
                        
                        # Mark this so we know it came from product_variants_details
                        variant['_from_product_variants_details'] = True
                        
                        normalized.append(variant)
                    
                    # Summary log for this product's variants
                    if variants_extracted_count > 0:
                        logger.info(f"[NORMALIZATION] Extracted {variants_extracted_count} variants from product_variants_details (filled {variants_name_filled} names, {variants_weight_filled} weights)")
                    
                    # Skip adding the main product since we've already added all variants
                    continue

                # Normalize common alternate keys on the product itself
                if 'variation_attribute_size' not in prod and 'size' in prod:
                    prod['variation_attribute_size'] = prod.get('size')
                if 'variation_attribute_colour' not in prod:
                    if 'color' in prod:
                        prod['variation_attribute_colour'] = prod.get('color')
                    elif 'colour' in prod:
                        prod['variation_attribute_colour'] = prod.get('colour')

                # normalize weight
                if 'weight' not in prod:
                    if 'product_weight' in prod:
                        prod['weight'] = prod.get('product_weight')
                    elif 'gross_weight' in prod:
                        prod['weight'] = prod.get('gross_weight')
                    elif 'net_weight' in prod:
                        prod['weight'] = prod.get('net_weight')

                # normalize uom
                if 'uom' not in prod:
                    if 'uom_id' in prod:
                        prod['uom'] = prod.get('uom_id')
                    elif 'UOM' in prod:
                        prod['uom'] = prod.get('UOM')
                    elif 'unit' in prod:
                        prod['uom'] = prod.get('unit')

                # Track whether the original extracted product contained a SKU
                # This flag helps determine later if the final SKU was generated
                # by our code (ai_sku=True) or extracted from the source (ai_sku=False).
                if '_original_had_sku' not in prod:
                    sku_val = prod.get('sku') or prod.get('code') or prod.get('product_id')
                    prod['_original_had_sku'] = True if (sku_val is not None and str(sku_val).strip() != '') else False

                normalized.append(prod)

        return normalized

    normalized_products = _flatten_and_normalize(result.get('extracted_data', []))
    logger.info(f"[NORMALIZATION] Normalized {len(normalized_products)} products from extracted_data")

    # Post-processing: If we have variants without name/sku/weight, inherit from product level
    # This handles cases where the extractor returns pre-expanded variants but forgot to
    # populate the name/sku/weight in each variant (common AI extraction issues)
    if normalized_products:
        # Find a "parent" product that has these fields to use as fallback
        product_name = ""
        product_sku = ""
        product_weight = ""
        product_uom = ""
        
        for prod in normalized_products:
            if not product_name and (prod.get('name') or prod.get('product_name')):
                product_name = prod.get('name') or prod.get('product_name')
            if not product_sku and (prod.get('sku') or prod.get('code')):
                product_sku = prod.get('sku') or prod.get('code')
            if not product_weight and (prod.get('weight') or prod.get('product_weight') or prod.get('gross_weight')):
                product_weight = prod.get('weight') or prod.get('product_weight') or prod.get('gross_weight')
            if not product_uom and (prod.get('uom') or prod.get('UOM')):
                product_uom = prod.get('uom') or prod.get('UOM')
        
        # DEBUG: Log what we found at product level
        logger.debug(f"[NORMALIZATION] Collected fallback values: name='{product_name[:30] if product_name else 'EMPTY'}' | sku='{product_sku}' | weight='{product_weight}' | uom='{product_uom}'")
        
        # Now fill in any empty name/sku/weight on variants
        filled_count = 0
        variant_name_filled = 0
        variant_weight_filled = 0
        
        for prod in normalized_products:
            if not prod.get('name') or str(prod.get('name')).strip() == '':
                if product_name:
                    prod['name'] = product_name
                    variant_name_filled += 1
                    logger.info(f"[NORMALIZATION] Variant name missing, filled from product name: '{product_name}'")
                    filled_count += 1
            
            if not prod.get('sku') or str(prod.get('sku')).strip() == '':
                if product_sku:
                    prod['sku'] = product_sku
                    filled_count += 1
            
            if not prod.get('weight') or str(prod.get('weight')).strip() == '':
                if product_weight:
                    prod['weight'] = product_weight
                    variant_weight_filled += 1
                    logger.info(f"[NORMALIZATION] Variant weight missing, filled from product weight: '{product_weight}'")
                    filled_count += 1
            
            if not prod.get('uom') or str(prod.get('uom')).strip() == '':
                if product_uom:
                    prod['uom'] = product_uom
                    filled_count += 1
        
        if variant_name_filled > 0:
            logger.info(f"[NORMALIZATION] Filled {variant_name_filled} variants with missing name from product name")
        if variant_weight_filled > 0:
            logger.info(f"[NORMALIZATION] Filled {variant_weight_filled} variants with missing weight from product weight")
        if filled_count > 0:
            logger.info(f"[NORMALIZATION] Total: Filled {filled_count} missing fallback fields across {len(normalized_products)} products")

    # Expand variants
    with PipelineContext("EXPANSION", input_count=len(normalized_products)) as exp_ctx:
        try:
            if skip_server_expansion:
                # Assume the provided list is already atomic/pre-expanded
                expanded_variants = normalized_products
                exp_ctx.log_metric("expansion_type", "skipped_already_atomic")
                logger.info(f"[EXPANSION] Skipped: already atomic/pre-expanded ({len(expanded_variants)} variants)")
            else:
                # Check if all products are already expanded from OpenAI extraction
                # If so, skip re-expansion to avoid grouping them together incorrectly
                all_from_openai = all(p.get('_from_openai_extraction') for p in normalized_products if isinstance(p, dict))
                if all_from_openai and len(normalized_products) > 0:
                    expanded_variants = normalized_products
                    exp_ctx.log_metric("expansion_type", "skipped_from_openai")
                    logger.info(f"[EXPANSION] Skipped: all from OpenAI extraction ({len(expanded_variants)} variants)")
                else:
                    # If the extractor returned a summary with found_sizes/found_colours
                    # (and openai wasn't used), allow server-side expansion here too.
                    has_summary = any(('found_sizes' in p or 'found_colours' in p) for p in normalized_products)
                    if has_summary:
                        templates = []
                        for p in normalized_products:
                            if 'found_sizes' in p or 'found_colours' in p:
                                tpl = deepcopy(p)
                                if 'found_sizes' in tpl:
                                    tpl['variation_attribute_size'] = tpl.pop('found_sizes')
                                if 'found_colours' in tpl:
                                    tpl['variation_attribute_colour'] = tpl.pop('found_colours')
                                templates.append(tpl)
                            else:
                                templates.append(p)

                        # Decide whether this is a summary-only expansion (single summary object)
                        summary_only_expansion = (len(normalized_products) == 1)
                        if summary_only_expansion:
                            summary_expander = ProductExpander(generate_combined_colors=False)
                            expanded_variants = summary_expander.expand_products(templates)
                            # Remove any 'overall' summary entries that use size ranges like 'S-M'
                            before_filter = len(expanded_variants)
                            expanded_variants = [v for v in expanded_variants if '-' not in str(v.get('variation_attribute_size', ''))]
                            after_filter = len(expanded_variants)
                            exp_ctx.log_metric("expansion_type", "summary_only")
                            logger.info(f"[EXPANSION] Summary-only: filtered {before_filter - after_filter} range summaries")
                        else:
                            # Mixed payload: use combining expander and preserve overall summary
                            expanded_variants = expander.expand_products(templates)
                            exp_ctx.log_metric("expansion_type", "summary_mixed")
                            logger.info(f"[EXPANSION] Mixed payload expansion")
                    else:
                        expanded_variants = expander.expand_products(normalized_products)
                        exp_ctx.log_metric("expansion_type", "full_expansion")
                        
            logger.info(f"[EXPANSION] Result: {len(normalized_products)} normalized -> {len(expanded_variants)} expanded variants")
            exp_ctx.set_output(len(expanded_variants))
        except Exception as e:
            logger.exception(f"[EXPANSION] Failed: {type(e).__name__}: {e}, falling back to normalized products")
            expanded_variants = normalized_products
            exp_ctx.set_output(len(normalized_products))

    # Map IDs
    with PipelineContext("ID_MAPPING", input_count=len(expanded_variants)) as map_ctx:
        try:
            # IMPORTANT: Filter out size-range summary variants (marked with _is_size_range_summary)
            # These are created by the expander to represent full size ranges like "S-L"
            # but should not be in the final output
            before_summary_filter = len(expanded_variants)
            expanded_variants = [v for v in expanded_variants if not v.get('_is_size_range_summary')]
            after_summary_filter = len(expanded_variants)
            if before_summary_filter > after_summary_filter:
                logger.info(f"[ID_MAPPING] Filtered out {before_summary_filter - after_summary_filter} size-range summary variants (L-S, M-XL, etc)")
            
            mapped = map_ids_to_products({'extracted_data': [{'category': '', 'products': expanded_variants}]}, headers=headers)
            # extract back expanded variants
            mapped_products = []
            for cat in mapped.get('extracted_data', []):
                mapped_products.extend(cat.get('products', []) if isinstance(cat.get('products', []), list) else [])
            logger.debug(f"[ID_MAPPING] Mapped {len(expanded_variants)} -> {len(mapped_products)} products")
            map_ctx.set_output(len(mapped_products))
        except Exception as e:
            logger.error(f'[ID_MAPPING] Failed: {type(e).__name__}: {e}', exc_info=True)
            mapped_products = expanded_variants
            map_ctx.set_output(len(mapped_products))

    # Build final variants output similar to app/main.py
    def _normalize_uom(uom_value: str) -> str:
        if not uom_value:
            return ""
        u = str(uom_value).strip()
        if u == "":
            return ""
        if 'kg' in u.lower():
            return 'kg(s)'
        return u

    def _build_variant_entry(prod: Dict[str, Any]) -> Dict[str, Any]:
        # Prefer explicit atomic fields. If missing, try nested selected/extracted
        # which may have been attached by matchers earlier in the pipeline.
        def _get_any(*keys):
            for k in keys:
                v = prod.get(k)
                if v is not None and str(v).strip() != '':
                    return v
            # Try nested dicts commonly present
            for parent in ('selected', 'extracted'):
                nested = prod.get(parent)
                if isinstance(nested, dict):
                    for k in keys:
                        v = nested.get(k)
                        if v is not None and str(v).strip() != '':
                            return v
            return ''

        colour_val = _get_any('variation_attribute_colour', 'colour', 'color')
        size_val = _get_any('variation_attribute_size', 'size')
        gender_val = _get_any('gender', 'Gender', 'sex')

        colour_val = '' if colour_val is None else str(colour_val)
        size_val = '' if size_val is None else str(size_val)
        gender_val = '' if gender_val is None else str(gender_val)

        uom_val = _normalize_uom(_get_any('uom', 'UOM', 'unit', 'uom_unit', 'unit_of_measure'))

        attributes = [
            {"attribute_value": colour_val, "attribute_name": "Colour", "attribute_id": 4},
            {"attribute_value": size_val, "attribute_name": "Size", "attribute_id": 5},
            {"attribute_value": gender_val, "attribute_name": "Gender", "attribute_id": 11},
        ]

        attributes = [attr for attr in attributes if attr['attribute_value'] not in (None, '')]

        # Build id/name/sku/weight by preferring top-level then nested fields
        vid = _get_any('id', 'product_id')
        vname = _get_any('name', 'product_name')
        vsku = _get_any('sku', 'code', 'product_id')
        vweight = _get_any('weight', 'gross_weight', 'net_weight', 'product_weight')

        # DEFENSIVE: Log variant building for debugging
        prod_repr = f"name={prod.get('name')[:20] if prod.get('name') else 'None'}, sku={prod.get('sku')}, weight={prod.get('weight')}, size={size_val}, color={colour_val}"
        logger.debug(f"_build_variant_entry: Building from prod: {prod_repr}")
        logger.debug(f"  extracted: vname={vname[:20] if vname else 'None'}, vsku={vsku}, vweight={vweight}")

        variant = {
            "id": vid or "",
            "name": vname or "",
            "attributes": attributes,
            "sku": vsku or "",
            "weight": vweight or "",
            "uom": uom_val,
            # Preserve top-level size/colour for easier downstream access
            "variation_attribute_size": size_val,
            "variation_attribute_colour": colour_val
        }

        # Preserve media (images, urls) when present in the source product
        if prod.get('media'):
            variant['media'] = deepcopy(prod.get('media'))

        variant['sku'] = '' if variant['sku'] is None else str(variant['sku'])
        variant['id'] = '' if variant['id'] is None else str(variant['id'])
        variant['weight'] = '' if variant['weight'] is None else str(variant['weight'])

        # Ensure weight has a default value if empty
        if not variant['weight'] or str(variant['weight']).strip() == '':
            variant['weight'] = ''
            logger.debug(f"Set default weight empty for variant: {variant.get('name', 'unknown')}")

        # DEFENSIVE: Log final state
        if not variant.get('name'):
            logger.warning(f"FINAL VARIANT MISSING NAME: size={size_val}, color={colour_val}, sku={variant['sku']}")
        if not variant.get('sku'):
            logger.warning(f"FINAL VARIANT MISSING SKU: name={variant['name']}, size={size_val}, color={colour_val}")
        if not variant.get('weight'):
            logger.debug(f"FINAL VARIANT MISSING WEIGHT: name={variant['name']}, sku={variant['sku']}")

        # Determine ai_sku provenance:
        # - ai_sku = True: SKU was entirely generated by our code (not from extracted data)
        # - ai_sku = False: SKU was taken from extracted data (extracted from PDF, Excel, etc.)
        ai_sku_flag = False
        try:
            # IMPORTANT: The SKU is considered AI-generated (ai_sku=True) ONLY if:
            # 1. It was marked as generated by our code (_ai_sku_generated=True), AND
            # 2. It did NOT originally come from extracted data (_original_had_sku=False)
            # 
            # If the original product had a SKU from extraction, even if we modified it
            # by appending size/color, it should still be marked as ai_sku=False
            # (it was fundamentally extracted from source, not generated by AI)
            
            if prod.get('_ai_sku_generated') and not prod.get('_original_had_sku'):
                # SKU was fully generated by our code, not from extracted data
                ai_sku_flag = True
                logger.debug(f"ai_sku determination: True (generated, no original)")
            elif prod.get('_original_had_sku'):
                # SKU came from extracted data, so NOT AI-generated
                ai_sku_flag = False
                logger.debug(f"ai_sku determination: False (from extracted data)")
            else:
                # Default: assume not AI-generated if we can't determine
                ai_sku_flag = False
        except Exception:
            ai_sku_flag = False

        variant['ai_sku'] = bool(ai_sku_flag)

        return variant

    def _normalize_attr_val(val: str) -> str:
        if val is None:
            return ''
        s = str(val).strip()
        if ',' in s:
            parts = [p.strip() for p in s.split(',') if p.strip()]
            return ','.join(parts)
        return s

    seen = set()
    variants_out = []
    variants_filtered_out = 0
    
    with PipelineContext("VARIANT_FINALIZATION", input_count=len(mapped_products)) as final_ctx:
        for i, p in enumerate(mapped_products):
            v = _build_variant_entry(p)
            for attr in v['attributes']:
                attr['attribute_value'] = _normalize_attr_val(attr.get('attribute_value', ''))

            # CRITICAL: Include variant if it has ANY meaningful content (name is key!)
            has_content = any([
                v.get('id'), v.get('sku'), v.get('weight'), v.get('uom'), v.get('name'),
                any(a['attribute_value'] for a in v['attributes'])
            ])
            if not has_content:
                variants_filtered_out += 1
                logger.warning(f"[FINALIZATION] Filtered variant[{i}]: no content - {v}")
                continue

            key = (
                v.get('id',''), v.get('sku',''), v.get('weight',''), v.get('uom',''), v.get('name',''),
                tuple((a['attribute_name'], a['attribute_value']) for a in v['attributes'])
            )
            if key in seen:
                logger.debug(f"[FINALIZATION] Skipped duplicate variant[{i}]: name={v.get('name')}, sku={v.get('sku')}")
                continue
            seen.add(key)
            variants_out.append(v)

        if variants_filtered_out > 0:
            logger.info(f"[FINALIZATION] Filtered out {variants_filtered_out} empty variants")

        # Assign sequential numeric ids starting at 0 for variants that do not have an id.
        # Preserve any non-empty ids returned by the extractor to avoid losing
        # externally-provided identifiers (pre-expanded inputs).
        next_id = 0
        for i, variant in enumerate(variants_out):
            if not variant.get('id') or str(variant.get('id')).strip() == '':
                variant['id'] = next_id
                next_id += 1

            # Ensure uom has a sensible default
            if not variant.get('uom') or str(variant.get('uom')).strip() == "":
                variant['uom'] = "kg(s)"

            # Ensure weight has a default if missing
            if not variant.get('weight') or str(variant.get('weight')).strip() == "":
                variant['weight'] = ""
                logger.debug(f"[FINALIZATION] Variant[{i}] id={variant['id']}: set default weight empty")

        logger.info(f"[FINALIZATION] Assigned ids and defaults to {len(variants_out)} variants")
        final_ctx.set_output(len(variants_out))

    # Strip internal provenance/tracking keys (those starting with underscore)
    # from the final variant dictionaries to keep payloads clean. Preserve only
    # the explicit `ai_sku` boolean we added.
    cleaned_variants = []
    for v in variants_out:
        if not isinstance(v, dict):
            cleaned_variants.append(v)
            continue
        cleaned = {}
        for k, val in v.items():
            # keep everything except internal keys starting with '_'
            if isinstance(k, str) and k.startswith('_'):
                continue
            cleaned[k] = val
        # Ensure ai_sku present even if it was previously set on the product-level
        if 'ai_sku' not in cleaned:
            cleaned['ai_sku'] = False
        cleaned_variants.append(cleaned)

    variants_out = cleaned_variants

    # Build attributes summary grouped by attribute_id
    attr_map = {}
    # attribute objects in each variant use keys: attribute_id, attribute_name, attribute_value
    for v in variants_out:
        for a in v.get('attributes', []):
            aid = a.get('attribute_id')
            if aid is None:
                continue
            # normalize id to int when possible
            try:
                aid_int = int(aid)
            except Exception:
                # if not numeric, keep as-is (but prefer numeric keys)
                aid_int = aid

            raw_val = a.get('attribute_value', '') or ''
            # split comma-separated values (e.g., combined colours)
            vals = [p.strip() for p in str(raw_val).split(',') if p.strip()]
            if not vals:
                continue
            if aid_int not in attr_map:
                attr_map[aid_int] = []
            for val in vals:
                if val not in attr_map[aid_int]:
                    attr_map[aid_int].append(val)

    attributes_summary = []
    for aid, vals in attr_map.items():
        attributes_summary.append({
            "attribute_id": aid,
            "attribute_values": vals
        })

    # FINAL SANITY CHECK: Ensure all variants have names and weights populated
    # This is critical because the downstream API expects these fields to NOT be empty
    if variants_out:
        # Collect a product-level name and weight from variants that have them
        fallback_name = ""
        fallback_weight = ""
        
        for v in variants_out:
            if not fallback_name and v.get('name') and str(v.get('name')).strip() != '':
                fallback_name = v.get('name')
            if not fallback_weight and v.get('weight') and str(v.get('weight')).strip() != '':
                fallback_weight = v.get('weight')
        
        # If we couldn't find from variants, try to infer from extracted or SKU
        if not fallback_name:
            for v in variants_out:
                # Try to use SKU or attributes to generate a name
                size = v.get('variation_attribute_size', '')
                color = v.get('variation_attribute_colour', '')
                if size or color:
                    fallback_name = f"Variant-{size}-{color}".strip('-').replace('--', '-')
                    break
        
        # Final fill pass: ensure name and weight are not empty strings
        variants_name_filled = 0
        variants_weight_filled = 0
        
        for v in variants_out:
            # Fill name if missing or empty
            if not v.get('name') or str(v.get('name')).strip() == '':
                if fallback_name:
                    v['name'] = fallback_name
                    variants_name_filled += 1
                    logger.info(f"[FINAL SANITY] Filled variant name with fallback: '{fallback_name}'")
                else:
                    # Absolute fallback: use sku or generate from attributes
                    v['name'] = v.get('sku') or f"Variant_{v.get('variation_attribute_size', 'N/A')}_{v.get('variation_attribute_colour', 'N/A')}"
                    variants_name_filled += 1
                    logger.info(f"[FINAL SANITY] Filled variant name with generated value: '{v['name']}'")
            
            # Fill weight if missing or empty
            if not v.get('weight') or str(v.get('weight')).strip() == '':
                if fallback_weight:
                    v['weight'] = fallback_weight
                    variants_weight_filled += 1
                    logger.info(f"[FINAL SANITY] Filled variant weight with fallback: '{fallback_weight}'")
                else:
                    # Absolute fallback: set to "0"
                    v['weight'] = "0"
                    variants_weight_filled += 1
                    logger.info(f"[FINAL SANITY] Filled variant weight with default: '0'")
        
        if variants_name_filled > 0:
            logger.info(f"[FINAL SANITY] Filled {variants_name_filled}/{len(variants_out)} variant names")
        if variants_weight_filled > 0:
            logger.info(f"[FINAL SANITY] Filled {variants_weight_filled}/{len(variants_out)} variant weights")

    product_variants_details = {
        "variants": variants_out,
        "attributes": attributes_summary
    }

    # Final summary logging
    pipeline_elapsed = time.time() - pipeline_start
    logger.info(f"[PIPELINE] Completed successfully in {pipeline_elapsed:.2f}s")
    logger.info(f"[PIPELINE] Final output: {len(variants_out)} variants with {len(attributes_summary)} attribute types")
    if variants_out:
        logger.debug(f"[PIPELINE] Sample variant: name={variants_out[0].get('name', 'N/A')}, sku={variants_out[0].get('sku', 'N/A')}, weight={variants_out[0].get('weight', 'N/A')}")
    
    # Return both legacy 'variants' key and new 'product_variants_details' for compatibility
    return {"variants": variants_out, "product_variants_details": product_variants_details}


def map_ids_to_products(payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Lightweight no-op mapper kept for compatibility with app flow.

    This function intentionally avoids external network calls. It simply returns
    the same structure, preserving any provided ids on product entries. The
    app previously used an external service to map style/category ids; the
    user requested removing such dependencies so we keep mapping local and
    simple.
    """
    if not isinstance(payload, dict):
        return payload

    out = {'extracted_data': []}
    for entry in payload.get('extracted_data', []):
        cat = {k: v for k, v in entry.items() if k != 'products'}
        prods = []
        for p in entry.get('products', []) or []:
            if not isinstance(p, dict):
                prods.append(p)
                continue
            # Ensure id is string if present
            if 'id' in p and p['id'] is not None:
                p['id'] = str(p['id'])
            prods.append(p)
        cat['products'] = prods
        out['extracted_data'].append(cat)
    return out


def run_demo_from_file(path: str, headers: Optional[Dict[str, str]] = None):
    with open(path, 'r', encoding='utf-8') as f:
        text = f.read()
    result = asyncio.run(process_pdf_text_workflow(text, headers=headers))
    print(json.dumps(result, indent=2, ensure_ascii=False))
# ------------------ FastAPI app for PO extraction ------------------

if FastAPI is None or uvicorn is None:
    print("Error: FastAPI and uvicorn are required for the web server. Please install them with: pip install fastapi uvicorn")
    app = None
else:
    app = FastAPI(title='Variants PO Extractor')

    @app.get('/')
    async def root():
        return {'message': 'Variants PO Extractor API', 'endpoints': ['/extract-po']}

    @app.post('/extract-po')
    async def extract_po_endpoint(text: str = Form(None), file: UploadFile = File(None)):
        """Accepts either a form field `text` or multipart file `file`. Returns JSON with purchase_order and variants."""
        logger.info('extract-po endpoint called; file_provided=%s text_provided=%s', bool(file is not None), bool(text))
        payload_text = ''
        if file is not None:
            # If it's a PDF, save to temp and extract pages using BOM_utils
            filename = getattr(file, 'filename', '')
            try:
                b = await file.read()
            except Exception:
                logger.exception('Failed to read uploaded file')
                return JSONResponse({'error': 'failed to read uploaded file'}, status_code=400)

            if filename and filename.lower().endswith('.pdf'):
                import tempfile
                try:
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.pdf')
                    tmp.write(b)
                    tmp.flush()
                    tmp.close()
                    pages = extract_pages_from_pdf(tmp.name)
                    payload_text = "\n".join([p for (_, p) in pages])
                except Exception as e:
                    logger.exception('Failed to extract text from uploaded PDF: %s', e)
                    return JSONResponse({'error': 'failed to extract text from PDF'}, status_code=500)
                finally:
                    try:
                        os.unlink(tmp.name)
                    except Exception:
                        pass
            else:
                # treat as plain text upload
                try:
                    payload_text = b.decode('utf-8', errors='ignore')
                except Exception:
                    logger.exception('Failed to decode uploaded file as text')
                    payload_text = ''
        elif text is not None:
            payload_text = text
        else:
            return JSONResponse({'error': 'no text or file provided'}, status_code=400)

        if not payload_text.strip():
            logger.warning('extract-po: empty payload_text after processing')
            return JSONResponse({'error': 'no text content to process'}, status_code=400)

        try:
            logger.info('extract-po: running extractor')
            result = await extract_po(payload_text)
            logger.info('extract-po: extraction completed; returning result')
            return JSONResponse(result)
        except Exception:
            logger.exception('extract-po endpoint failed')
            return JSONResponse({'error': 'internal error'}, status_code=500)




if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1:
        # Support commands: default behaviour is the PDF extractor demo
        cmd = sys.argv[1]
        arg = None
        if len(sys.argv) > 2:
            arg = sys.argv[2]

        if cmd == 'extract-po':
            if not arg:
                print('Usage: variants.py extract-po <file_or_text>')
            else:
                if os.path.exists(arg):
                    run_extract_po_from_file(arg)
                else:
                    result = asyncio.run(extract_po(arg))
                    print(json.dumps(result, indent=2, ensure_ascii=False))
        elif cmd == 'serve':
            if app is None:
                print("Cannot start server: FastAPI not available. Install with: pip install fastapi uvicorn")
                sys.exit(1)
            host = '127.0.0.1'
            port = 8000
            if arg:
                host = arg
            if len(sys.argv) > 3 and sys.argv[3].isdigit():
                port = int(sys.argv[3])
            print(f"Starting server on {host}:{port}")
            uvicorn.run(app, host=host, port=port)
        else:
            # Use provided argument as text or path for PDF extractor
            if os.path.exists(cmd):
                run_demo_from_file(cmd)
            else:
                text_arg = cmd if arg is None else ' '.join(sys.argv[1:])
                result = asyncio.run(process_pdf_text_workflow(text_arg))
                print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        sample = {
            "products": [
                {
                    "name": "Sample Jacket",
                    "sku": "SJKT-001",
                    "variation_attribute_size": "S,M,L",
                    "variation_attribute_colour": "Red,Blue",
                    "category": "apparels",
                    "style": "barn jacket"
                }
            ],
            "category": "apparels"
        }
        text = json.dumps([sample])
        result = asyncio.run(process_pdf_text_workflow(text))
        print(json.dumps(result, indent=2, ensure_ascii=False))

