import requests
import re
from rapidfuzz import process, fuzz
import os
from dotenv import load_dotenv

# Load from .env
load_dotenv()
from logger import setup_logger

# module logger
logger = setup_logger(__name__)

LCA_DOMAIN = os.getenv("LCA_DOMAIN")
CATEGORY_DOMAIN = os.getenv("PRODUCT_DOMAIN")

CATEGORY_API = f"{CATEGORY_DOMAIN}/api/2023-03/product/category_data"                
SUBCATEGORY_API = f"{CATEGORY_DOMAIN}/api/2023-03/component/component-template-by-subcategory"
ATTRIBUTE_API = f"{LCA_DOMAIN}/api/v2023-03/product/subcategory/218/attributes"


def get_category_id(category_name: str, headers=None) -> int:
    """
    Get the category_id for a given category name from CATEGORY_API.
    """
    request_headers = headers.copy() if headers else {}
    request_headers['content-type'] = 'application/json'
    response = requests.get(CATEGORY_API, headers=request_headers)
    response.raise_for_status()
    data = response.json()

    for cat in data.get("data", {}).get("category", []):
        if cat.get("name", "").strip().lower() == category_name.strip().lower():
            return cat.get("category_id")

    raise ValueError(f"Category '{category_name}' not found.")


def get_subcategory_id(sub_category_name: str, headers=None) -> int:
    request_headers = headers.copy() if headers else {}
    request_headers['content-type'] = 'application/json'
    response = requests.get(CATEGORY_API, headers=request_headers)
    response.raise_for_status()
    data = response.json()

    # Access the flat 'subcategory' list inside 'data'
    for subcat in data.get("data", {}).get("subcategory", []):
        if subcat.get("name", "").strip().lower() == sub_category_name.strip().lower():
            return subcat.get("subcategory_id")
            # breakpoint()
    raise ValueError(f"Subcategory '{sub_category_name}' not found.")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()

def get_style_id(style_name: str, headers=None) -> int:
    """
    Get style_id for a given style name from CATEGORY_API with robust matching:
    1) Exact (case/space-insensitive)
    2) Alias map (e.g., 'Quilted Barn Jacket' -> 'Other')
    3) Fuzzy match (WRatio >= 75)
    4) Fallback to 'Other' if present
    """
    request_headers = headers.copy() if headers else {}
    request_headers['content-type'] = 'application/json'
    response = requests.get(CATEGORY_API, headers=request_headers)
    response.raise_for_status()
    data = response.json()

    styles = data.get("data", {}).get("style", [])
    if not styles:
        raise ValueError("No styles returned by CATEGORY_API")

    target = _norm(style_name)

    # 1) Exact match
    for st in styles:
        if _norm(st.get("name")) == target:
            return st.get("style_id")

    # 2) Alias map (add whatever aliases you need)
    ALIASES = {
        "quilted barn jacket": "other",
        "barn jacket": "other",
        "quilted jacket": "other",
        # add more mappings if needed
    }
    alias = ALIASES.get(target)
    if alias:
        for st in styles:
            if _norm(st.get("name")) == _norm(alias):
                return st.get("style_id")

    # 3) Fuzzy match
    style_names = [st.get("name", "") for st in styles]
    match = process.extractOne(style_name, style_names, scorer=fuzz.WRatio, score_cutoff=75)
    if match:
        best_name, score, idx = match
        return styles[idx].get("style_id")

    # 4) Fallback to "Other" if exists
    for st in styles:
        if _norm(st.get("name")) == "other":
            return st.get("style_id")

    # If nothing matched, raise as before
    raise ValueError(f"Style '{style_name}' not found.")



def get_mandatory_component_type_ids(response_json: dict) -> list:
    allowed_components = response_json.get("result", {}).get("componentTemplate", {}).get("allowedComponentTypes", [])
    mandatory_ids = [item['componentType']['id'] for item in allowed_components] 
    mandatory_names = [item['componentType']['name'] for item in allowed_components] 
    component_data = [item for item in allowed_components]
    
    return component_data


def get_component_template_by_subcategory(subcategory_id: int, headers=None):
    request_headers = headers.copy() if headers else {}
    request_headers['content-type'] = 'application/json'
    url = f"{SUBCATEGORY_API}?subcategory={subcategory_id}"
    response = requests.get(url, headers=request_headers)
    data  = response.json()
    response.raise_for_status()
    component_data = get_mandatory_component_type_ids(data)
    return component_data



def get_attributes_by_subcategory(subcategory_id: int) -> dict:
    url = f"{LCA_DOMAIN}/api/v2023-03/product/subcategory/{subcategory_id}/attributes"

    headers = {
        "accept": "application/json, text/plain, */*",
        "authorization": f"Bearer {os.getenv('ACCESS_TOKEN')}",
        "gs-id-token": os.getenv("ID_TOKEN"),
        "gs-refresh-token": os.getenv("REFRESH_TOKEN"),
        "origin": os.getenv("ORIGIN"),
        "referer": os.getenv("REFERER"),
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    }

    try:
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as e:
        logger.error("Error calling attributes API for subcategory %s: %s", subcategory_id, e)
        return {}

def client_library_api(extracted_ids, headers=None):
    """
    Call 'component/component-type' API with extracted_ids in request body.
    """
    url = f"{CATEGORY_DOMAIN}/api/2023-03/component/component-type"

    request_headers = headers.copy() if headers else {}
    request_headers['content-type'] = 'application/json'
    
    body = {
        "component_type_ids": [*range(0,400)],
        "raw_material_ids": None
    }

    try:
        response = requests.post(url, headers=request_headers, json=body)
        response.raise_for_status()
        logger.info(
            "Component-type API called successfully: url=%s, requested_count=%d, response_status=%s",
            url,
            len(extracted_ids) if extracted_ids is not None else 0,
            response.status_code,
        )
        return response.json()
    except requests.RequestException as e:
        logger.exception("Error calling component-type API: url=%s, error=%s", url, e)
        return {"error": str(e)}

# Existing functions ke saath ye add karo
def greenstory_library_api(extracted_ids, headers=None):
    """
    Call component_type API with extracted_ids in request body
    """
    url = f"{LCA_DOMAIN}/api/v1/template-chain/template_chain_nodes/component_type"
    
    # Use provided headers or default HEADERS
    request_headers = headers.copy() if headers else {}
    request_headers['content-type'] = 'application/json'
    
    # Prepare request body
    body = {
        "component_type_ids": [*range(0,400)],
        "raw_material_ids": None
    }
    
    try:
        response = requests.post(url, headers=request_headers, json=body)
        response.raise_for_status()
        logger.info(
            "Greenstory component-type API called successfully: url=%s, requested_count=%d, response_status=%s",
            url,
            len(extracted_ids) if extracted_ids is not None else 0,
            response.status_code,
        )
        return response.json()
    except requests.RequestException as e:
        logger.exception("Error calling Greenstory component_type API: url=%s, error=%s", url, e)
        return {"error": str(e)}