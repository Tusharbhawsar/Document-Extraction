# Async function to get cached client suppliers (for use in FastAPI endpoints)
import asyncio
import json
import os
import re
import logging
import importlib.util
import sys
import pathlib
from fastapi import Request
from rapidfuzz import fuzz
import asyncio
import requests, time
from dotenv import load_dotenv
import threading

load_dotenv()
LCA_DOMAIN = os.getenv("LCA_DOMAIN")


# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(os.path.dirname(__file__), 'api_calls.log'), mode='a'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Threshold for client supplier match (used in matching logic)
CLIENT_SUPPLIER_THRESHOLD = 0.8  # Default threshold for client supplier matching

def normalize_supplier_name(name):
    """
    Enhanced supplier name normalization for better fuzzy matching.
    Handles common variations and removes noise words.
    """
    if not name:
        return ""

    # Convert to string and lowercase
    name = str(name).lower().strip()

    # Remove extra whitespace
    name = re.sub(r'\s+', ' ', name)

    # Common business suffix patterns to remove
    business_suffixes = [
        r'\b(pvt\.?\s*ltd\.?|private\s*limited|p\.?\s*ltd\.?|pvt\s+ltd)\b',
        r'\b(ltd\.?|limited|ltd|limitee)\b',
        r'\b(inc\.?|incorporated|inc|corp\.?|corporation|corp)\b',
        r'\b(co\.?|company|co|llc|llp|llc\.?|llp\.?)\b',
        r'\b(mills?|textiles?|industries?|enterprises?|group)\b',
        r'\b(international|int\'l|global|worldwide)\b',
        r'\b(india|indian|indian\s+subcontinent)\b',
        r'\b(and|&|n|\+|\s+and\s+)\b',
        r'\b(ltd\.?\s*co\.?|co\.?\s*ltd\.?)\b',
        r'\b(private|public|joint\s*stock)\b',
        r'\b(hong\s+kong|hk)\b',
        r'\b(china|vietnam|taiwan|korea)\b',
        r'\b(usa|us|america|american)\b'
    ]

    for suffix in business_suffixes:
        name = re.sub(suffix, '', name, flags=re.IGNORECASE)

    # Remove special characters but keep spaces, dots, and hyphens
    name = re.sub(r'[^\w\s.-]', '', name)

    # Remove multiple consecutive dots or hyphens
    name = re.sub(r'[.-]{2,}', '', name)

    # Clean up extra spaces again
    name = re.sub(r'\s+', ' ', name).strip()

    # Remove leading/trailing dots and hyphens
    name = name.strip('.-')

    return name
async def get_cached_client_suppliers(headers=None, request=None):
    loop = asyncio.get_event_loop()
    # Run the sync fetch in a thread to avoid blocking
    names, full_data, _ = await loop.run_in_executor(None, fetch_all_client_suppliers, headers, True, request)
    return names, full_data
# --- Client Supplier API Utilities for 5-Stage Cascading ---
_client_supplier_cache = {
    'names': None,
    'full_data': None,  # Cache full supplier data
    'metadata': None
}

# API_URL = 'https://new-supplier-service-dev.greenstory.ca/api/brand'
API_URL=os.getenv("CLIENT_SUPPLIER_API_URL")




def fetch_all_client_suppliers(headers=None, use_cache=True, request=None):
    """
    Fetch and cache all supplier names from the database based on authenticated user's company_id.
    Queries suppliers.supplier table where brand_id = company_id.
    Returns:
        list: List of supplier names (lowercased, deduplicated)
    """
    if use_cache and _client_supplier_cache['names'] is not None:
        return _client_supplier_cache['names'], _client_supplier_cache['full_data'], _client_supplier_cache['metadata']

    # Get company_id from request state (set by middleware)
    company_id = None
    if request and hasattr(request, 'state') and hasattr(request.state, 'company_id'):
        company_id = request.state.company_id

    if not company_id:
        logger.error("No company_id found in request state - authentication middleware may not be working")
        return [], [], {'error': 'No company_id available'}

    import requests
    all_names = []
    all_suppliers = []  # Store full supplier data
    metadata = {'total_pages': 1, 'total_records': 0, 'current_page': 1}

    logger.info(f"Fetching suppliers from database for company_id: {company_id}")

    try:
        # Get database connection
        from facility import get_database_connection, supplier_table
        from sqlalchemy import select, bindparam
        engine = get_database_connection()
        if engine is None:
            logger.error("Failed to get database connection")
            return [], [], {'error': 'Database connection failed'}

        # Query suppliers for the authenticated user's company using SQLAlchemy constructs
        stmt = select(
            supplier_table.c.id,
            supplier_table.c.name,
            supplier_table.c.type_ids,
            supplier_table.c.county_code,
            supplier_table.c.phone_number,
            supplier_table.c.email,
            supplier_table.c.industry,
            supplier_table.c.website,
            supplier_table.c.description,
            supplier_table.c.address,
            supplier_table.c.verify_status,
            supplier_table.c.adding_status,
            supplier_table.c.gs_supplier_id,
            supplier_table.c.audited,
            supplier_table.c.active,
            supplier_table.c.is_duplicate,
            supplier_table.c.is_public,
            supplier_table.c.edit_by,
            supplier_table.c.modified_at,
            supplier_table.c.added_by,
            supplier_table.c.brand_id,
            supplier_table.c.created_at,
        ).where(supplier_table.c.brand_id == bindparam("company_id"))
        
        logger.info(f"Executing SQLAlchemy database query for company_id: {company_id}")

        with engine.connect() as conn:
            result = conn.execute(stmt, {"company_id": company_id})
            rows = result.fetchall()

        logger.info(f"Found {len(rows)} suppliers for company_id: {company_id}")

        # Process results
        for row in rows:
            supplier_data = dict(row._mapping)

            # Create supplier object in the expected format
            supplier_obj = {
                'supplier': {
                    'id': supplier_data.get('id'),
                    'name': supplier_data.get('name', ''),
                    'created_at': str(supplier_data.get('created_at', '')),
                    'modified_at': str(supplier_data.get('modified_at', '')),
                    'active': supplier_data.get('active', True),
                    'address': parse_address_data(supplier_data),
                    'verify_status': supplier_data.get('verify_status', '')
                }
            }

            name = supplier_obj['supplier'].get('name', '').strip()
            if name:
                all_names.append(name)
                all_suppliers.append(supplier_obj)

        # Update metadata
        metadata['total_records'] = len(all_suppliers)
        logger.info(f"Successfully fetched {len(all_names)} unique supplier names from database")

    except Exception as e:
        logger.error(f"Error fetching suppliers from database: {e}")
        return [], [], {'error': str(e)}

    # Process and cache results
    if all_names:
        # Lowercase and deduplicate names
        names = list(dict.fromkeys([n.lower() for n in all_names if n]))
        logger.info(f"Processed {len(names)} unique supplier names from {len(all_names)} total records")
        logger.debug(f"All supplier names: {names}")
    else:
        names = []
        logger.warning("No supplier names were fetched from database")

    _client_supplier_cache['names'] = names
    _client_supplier_cache['full_data'] = all_suppliers  # Cache full supplier data
    _client_supplier_cache['metadata'] = metadata

    return names, all_suppliers, metadata

def parse_address_data(supplier_data):
    """
    Parse address data from supplier data, handling both separate columns and JSON string formats.
    Also handles cases where address is already parsed as a dict.
    Returns a standardized address dictionary.
    """
    import json
    
    # Default address structure
    address = {
        'city': '',
        'state': '',
        'country': '',
        'postal_code': '',
        'address_line_one': '',
        'geo_code': '',
        'latitude': '',
        'longitude': ''
    }
    
    # Since geo_code, latitude, longitude columns don't exist, 
    # we only parse from the address JSON string or dict
    address_json_str = supplier_data.get('address', '')
    
    # Handle case where address is already parsed as dict
    if isinstance(address_json_str, dict):
        address.update({
            'city': address_json_str.get('city', ''),
            'state': address_json_str.get('state', ''),
            'country': address_json_str.get('country', ''),
            'postal_code': address_json_str.get('postal_code', ''),
            'address_line_one': address_json_str.get('address_line_one', ''),
            'geo_code': address_json_str.get('geo_code', ''),
            'latitude': str(address_json_str.get('latitude', '')),
            'longitude': str(address_json_str.get('longitude', ''))
        })
        return address
    
    # Handle case where address is a JSON string
    if address_json_str and isinstance(address_json_str, str):
        # Try to parse as JSON
        try:
            parsed_address = json.loads(address_json_str)
            if isinstance(parsed_address, dict):
                address.update({
                    'city': parsed_address.get('city', ''),
                    'state': parsed_address.get('state', ''),
                    'country': parsed_address.get('country', ''),
                    'postal_code': parsed_address.get('postal_code', ''),
                    'address_line_one': parsed_address.get('address_line_one', ''),
                    'geo_code': parsed_address.get('geo_code', ''),
                    'latitude': str(parsed_address.get('latitude', '')),
                    'longitude': str(parsed_address.get('longitude', ''))
                })
        except (json.JSONDecodeError, TypeError) as e:
            logger.warning(f"Failed to parse address JSON: {address_json_str}, error: {e}")
    
    return address
    """
    Check if a supplier name is in the client supplier list with fuzzy matching.
    Args:
        name (str): Supplier name to check
        client_suppliers (list): List of client supplier names (optional)
        threshold (float): Fuzzy matching threshold (lowered to 70%)
    Returns:
        tuple: (is_client, client_data, client_score)
    """
    if not name:
        return False, None, 0.0

    # Get client suppliers if not provided
    if client_suppliers is None:
        names, _, _ = fetch_all_client_suppliers(headers=None, use_cache=True, request=None)
        client_suppliers = names

    # Normalize the input name
    normalized_name = normalize_supplier_name(name)

    # Exact match first
    for supplier in client_suppliers:
        if normalize_supplier_name(supplier) == normalized_name:
            return True, {"name": supplier, "id": None}, 100.0

    # Fuzzy match if no exact match
    from rapidfuzz import process
    matches = process.extract(normalized_name, [normalize_supplier_name(s) for s in client_suppliers], limit=1)
    if matches and matches[0][1] >= threshold:
        best_match_idx, score = matches[0]
        original_match = client_suppliers[best_match_idx]
        return True, {"name": original_match, "id": None}, score

    return False, None, 0.0

_UOM_TO_KG = {
    "kg": 1.0, "kilogram": 1.0, "kilograms": 1.0,
    "g": 0.001, "gram": 0.001, "grams": 0.001,
    "mg": 1e-6, "milligram": 1e-6, "milligrams": 1e-6,
    "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237, "pounds": 0.45359237,
    "oz": 0.028349523125, "ounce": 0.028349523125, "ounces": 0.028349523125,
}


def make_json_safe(obj):
    """
    Recursively convert objects to JSON-serializable format.
    Handles common non-serializable types like datetime, numpy types, pandas types, and traceback objects.
    """
    try:
        import pandas as pd, numpy as np, datetime as dt
    except Exception:
        pd = np = dt = None  # best-effort if unavailable

    if isinstance(obj, dict):
        return {k: make_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [make_json_safe(v) for v in obj]
    if pd and isinstance(obj, (pd.Timestamp, pd.Timedelta)):
        return str(obj)
    if np and isinstance(obj, (np.integer, np.floating, np.bool_)):
        return obj.item() if hasattr(obj, "item") else float(obj) if isinstance(obj, float) else int(obj)
    if "datetime" in str(type(obj)):
        # works for datetime, date, time across modules
        try:
            return obj.isoformat()
        except Exception:
            return str(obj)
    # Handle traceback objects
    if hasattr(obj, 'tb_frame') and hasattr(obj, 'tb_next'):
        import traceback
        return "".join(traceback.format_exception(type(obj), obj, obj))
    return obj


def enforce_single_primary(components: list) -> list:
    """
    Ensure exactly one primary at most:
    - Coerce None -> False
    - If multiple True, keep only the first seen True, others False
    - If none True, leave all False (no guessing)
    """
    # Normalize None -> False
    for c in components:
        c["is_primary"] = bool(c.get("is_primary", False))

    # Find first True
    first_idx = next((i for i, c in enumerate(components) if c["is_primary"]), None)

    # If more than one True, keep only the first
    if first_idx is not None:
        for i, c in enumerate(components):
            c["is_primary"] = (i == first_idx)

    return components




def _normalize_uom_display(uom_raw: str) -> str:
    if not uom_raw:
        return uom_raw
    s = str(uom_raw).strip().lower()

    # canonical → dropdown labels
    if s in ("kg", "kgs", "kilogram", "kilograms"):
        return "kg(s)"
    if s in ("g", "gram", "grams"):
        return "Gram(s)"
    if s in ("mg", "milligram", "milligrams"):
        return "Milligram(s)"
    if s in ("t", "ton", "tons", "tonne", "tonnes", "metric ton", "metric tons", "mt"):
        return "Metric tons(s)"

    return uom_raw

def _parse_mass_to_kg(text: str):
    """
    Accepts: '0.345 kg', '395 g', '1.2lbs', '12 oz', '0,345 kg'
    Returns: float kg value | None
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

def _excel_bytes_to_text_csv_or_xlsx(xbytes: bytes, file_ext: str) -> str:
    """CSV/XLSX ko plain text (B,C,D ya pura sheet) me badal do."""
    import pandas as _pd
    from io import BytesIO
    if file_ext == ".csv":
        df = _pd.read_csv(BytesIO(xbytes), header=None)
    else:
        df = _pd.read_excel(BytesIO(xbytes), sheet_name=0, header=None)
    return df.fillna("").astype(str).to_string(index=False, header=False)


def print_status(message):
    """Print important status to both terminal and log file"""
    print(f"STATUS: {message}")
    logger.info(f"STATUS: {message}")

def validate_client_api_response(response_data):
    """
    Validate that the client API response matches the expected structure.
    Expected structure: {"success": true, "result": {"components": [...], "metadata": {...}}}
    """
    try:
        if not isinstance(response_data, dict):
            return False, f"Response is not a dictionary, got {type(response_data)}"
        
        if "success" not in response_data:
            return False, "Missing 'success' field in response"
        
        if "result" not in response_data:
            return False, "Missing 'result' field in response"
        
        result = response_data["result"]
        if not isinstance(result, dict):
            return False, f"'result' field is not a dictionary, got {type(result)}"
        
        if "components" not in result:
            return False, "Missing 'components' field in result"
        
        components = result["components"]
        if not isinstance(components, list):
            return False, f"'components' field is not a list, got {type(components)}"
        
        # Validate component structure if components exist
        if len(components) > 0:
            sample_component = components[0]
            expected_fields = ['id', 'public_name', 'internal_name', 'componentType', 'rawMaterials']
            missing_fields = [field for field in expected_fields if field not in sample_component]
            
            if missing_fields:
                logging.warning(f"Sample component missing fields: {missing_fields}")
            
            # Validate componentType structure
            if 'componentType' in sample_component:
                comp_type = sample_component['componentType']
                if not isinstance(comp_type, dict) or 'name' not in comp_type:
                    return False, "Invalid componentType structure - should have 'name' field"
        
        return True, f"Valid response with {len(components)} components"
        
    except Exception as e:
        return False, f"Validation error: {str(e)}"
    

def get_facility_module():
    facility_path = pathlib.Path(__file__).parent / "facility.py"
    spec = importlib.util.spec_from_file_location("facility", str(facility_path))
    facility = importlib.util.module_from_spec(spec)
    sys.modules["facility"] = facility
    spec.loader.exec_module(facility)
    return facility


# --- Supplier Info Caching and Async Batch Fetch ---
from cache import _facility_cache

async def fetch_suppliers_info_batch(supplier_ids):
    """
    FIXED: Fetch supplier info for a list of supplier_ids asynchronously, with caching.
    """
    facility = get_facility_module()
    
    # Remove duplicates while preserving order
    unique_ids = list(dict.fromkeys([sid for sid in supplier_ids if sid and str(sid).strip()]))
    
    # Check cache first
    with _facility_cache["lock"]:
        uncached = [sid for sid in unique_ids if sid not in _facility_cache["supplier_dict"]]
    
    if uncached:
        # Fetch all uncached suppliers in parallel
        try:
            logger.info(f"Fetching {len(uncached)} uncached supplier IDs: {uncached[:5]}...")  # Log first 5
            fetched_data = await asyncio.gather(*[facility.get_supplier_data(sid) for sid in uncached])
            
            # Update cache
            with _facility_cache["lock"]:
                for sid, data in zip(uncached, fetched_data):
                    _facility_cache["supplier_dict"][sid] = data
                    
            logger.info(f"Successfully cached {len(uncached)} supplier records")
        except Exception as e:
            logger.error(f"Error in batch supplier fetch: {e}")
            # Fill with None for failed fetches
            with _facility_cache["lock"]:
                for sid in uncached:
                    _facility_cache["supplier_dict"][sid] = None
    
    # Return results for all requested IDs
    results = {}
    with _facility_cache["lock"]:
        for sid in supplier_ids:
            if sid and str(sid).strip():
                results[sid] = _facility_cache["supplier_dict"].get(sid)
            else:
                results[sid] = None
    
    return results

def extract_component_type_ids(component_type_data, unique_component_types):
    """
    Extract IDs from component_type_data based on mandatory and matching types
    """
    extracted_ids = []
    not_found_types = []
    found_component_names = set()
    
    # Step 1: Extract mandatory component type IDs
    for item in component_type_data:
        if item.get('isMandatory') == True:
            component_type_id = item.get('componentType', {}).get('id')
            if component_type_id:
                extracted_ids.append(component_type_id)
                print(f"Mandatory component found: ID {component_type_id} - {item.get('componentType', {}).get('name')}")
    
    # Step 2: Match unique_component_types
    for unique_type in unique_component_types:
        type_found = False
        
        for item in component_type_data:
            component_name = item.get('componentType', {}).get('name', '')
            
            if (unique_type.lower() == component_name.lower() or 
                fuzz.ratio(unique_type.lower(), component_name.lower()) >= 85):
                
                component_type_id = item.get('componentType', {}).get('id')
                if component_type_id and component_type_id not in extracted_ids:
                    extracted_ids.append(component_type_id)
                    found_component_names.add(unique_type)
                    print(f"Matched component: '{unique_type}' -> ID {component_type_id} - {component_name}")
                elif component_type_id in extracted_ids:
                    found_component_names.add(unique_type)
                    print(f"Already included: '{unique_type}' -> ID {component_type_id}")
                type_found = True
                break
        
        if not type_found:
            not_found_types.append(unique_type)
            print(f" Component type '{unique_type}' NOT FOUND")
    
    print(f"\n Summary: {len(extracted_ids)} IDs extracted -> {extracted_ids}")
    
    return {
        'extracted_ids': extracted_ids,
        'not_found_types': not_found_types,
        'found_component_names': list(found_component_names)
    }

# Helper functions (same as before)
def fuzzy_match_component_type(input_type, allowed_types):
    best_match, best_score = None, 0
    for allowed_type in allowed_types:
        score = fuzz.token_sort_ratio(input_type.lower(), allowed_type.lower())
        if score > best_score:
            best_score, best_match = score, allowed_type
    return best_match if best_score >= 70 else None

def fetch_attributes_by_subcategory_id(subcategory_id: int, headers: dict) -> dict:
    # url = f"https://lca.service.dev.greenstory.ca/api/v2023-03/product/subcategory/{subcategory_id}/attributes"
    url = f"{LCA_DOMAIN}/api/v2023-03/product/subcategory/{subcategory_id}/attributes"
    try:
        resp = requests.get(url, headers=headers)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        return {"error": str(e)}

def get_weight_from_attributes(attributes_obj: dict, attr_category_value: str):
    try:
        data = attributes_obj.get("data", {})
        attribute_id = None
        for attr in data.get("attributes", []):
            if attr_category_value in attr.get("attribute_values", []):
                attribute_id = attr.get("attribute_id")
                break
        if attribute_id is None:
            return None
        for wm in data.get("weight_matrix", []):
            for av in wm.get("attribute_values", []):
                if av.get("attribute_id") == attribute_id and av.get("attribute_value") == attr_category_value:
                    return wm.get("weight")
        return None
    except Exception as err:
        logging.error(f"Weight lookup error: {err}")
        return None

WEBHOOK_AWAIT_MS = int(os.getenv("WEBHOOK_AWAIT_MS", "300"))

# ---------- helpers ----------
def _now_ms() -> int:
    return int(time.time() * 1000)


def build_webhook_headers_from_request(request: Request) -> dict:
    """
    Forward the incoming request auth headers to your webhook
    (useful when the webhook expects the same identity/tenant).
    If you prefer a fixed service token, use build_service_webhook_headers() instead.
    """
    return {
        "accept": "application/json, text/plain, */*",
        "authorization": request.headers.get("authorization", ""),
        "gs-id-token": request.headers.get("gs-id-token", ""),
        "gs-refresh-token": request.headers.get("gs-refresh-token", ""),
        "content-type": "application/json",
        "origin": os.getenv("ORIGIN"),
        "referer": os.getenv("REFERER"),
        "user-agent": request.headers.get("user-agent", "webhook-proxy/1.0"),
    }

def _silence_task_exceptions(task: asyncio.Task) -> None:
    # prevent "Task exception was never retrieved" warnings
    def _cb(t: asyncio.Task) -> None:
        try:
            _ = t.result()
        except Exception:
            pass
    task.add_done_callback(_cb)

async def _await_or_background(task: asyncio.Task):
    try:
        delivered, http_status, err = await asyncio.wait_for(
            asyncio.shield(task), timeout=WEBHOOK_AWAIT_MS / 1000.0
        )
        return {
            "pending": False,
            "delivered": delivered,
            "http_status": http_status,
            "error": err,
        }
    except asyncio.TimeoutError:
        _silence_task_exceptions(task)
        return {
            "pending": True,
            "delivered": False,
            "http_status": None,
            "error": None,
        }

import threading

def initialize_global_caches():
    """Initialize all global caches to prevent infinite loops and improve performance"""
    logger.info("Initializing global caches...")
    
    # Initialize supplier cache
    with _facility_cache["lock"]:
        if not _facility_cache["cache_initialized"]:
            _facility_cache["supplier_dict"] = {}
            _facility_cache["cache_initialized"] = True
            logger.info("Global supplier cache initialized")
    
    # Initialize admin suppliers cache (UPDATED: No longer loading facility table data)
    facility = get_facility_module()
    if _facility_cache["facilities_df"] is None:
        # Load admin suppliers data instead of facility table
        admin_suppliers_df = facility.get_all_db_supplier_names()
        _facility_cache["facilities_df"] = admin_suppliers_df  # Store admin suppliers for compatibility
        logger.info("Global admin suppliers cache initialized (replacing facility table)")
    
    logger.info("All global caches initialized successfully")

def get_supplier_cache_stats():
    """Get statistics about the supplier cache to help debug infinite loops"""
    with _facility_cache["lock"]:
        cache_size = len(_facility_cache["supplier_dict"])
        cache_initialized = _facility_cache["cache_initialized"]
        facilities_loaded = _facility_cache["facilities_df"] is not None
    
    return {
        "cache_size": cache_size,
        "cache_initialized": cache_initialized,
        "facilities_loaded": facilities_loaded
    }

# Initialize caches at module import - DISABLED: We clear caches before each run for fresh data
# initialize_global_caches()

def clear_all_caches():
    """Clear all application caches to force fresh data from DB/API"""
    logger.info("Clearing all application caches...")
    
    # Clear facility cache
    from cache import _facility_cache
    with _facility_cache["lock"]:
        _facility_cache["facilities_df"] = None
        _facility_cache["supplier_dict"] = {}
        _facility_cache["cache_initialized"] = False
    logger.info("Facility cache cleared")
    
    # Clear client supplier cache
    global _client_supplier_cache
    _client_supplier_cache = {
        'names': None,
        'full_data': None,
        'metadata': None
    }
    logger.info("Client supplier cache cleared")
    
    # Clear client library cache
    try:
        from component_matching_client_library import _client_library_cache
        _client_library_cache["embeddings"] = None
        _client_library_cache["index"] = None
        _client_library_cache["id_to_record"] = None
        _client_library_cache["data_hash"] = None
        logger.info("Client library cache cleared")
    except ImportError:
        logger.warning("Could not clear client library cache - module not available")
    
    # Clear GS library cache
    try:
        from component_matching_gs_library import _gs_library_cache
        _gs_library_cache["embeddings"] = None
        _gs_library_cache["index"] = None
        _gs_library_cache["id_to_record"] = None
        _gs_library_cache["data_hash"] = None
        logger.info("GS library cache cleared")
    except ImportError:
        logger.warning("Could not clear GS library cache - module not available")
    
    # Clear fuzzy cache
    try:
        from fuzzy_functions import _fuzzy_cache
        _fuzzy_cache["normalized_supplier_names"] = None
        _fuzzy_cache["supplier_names"] = None
        _fuzzy_cache["admin_suppliers_df"] = None
        _fuzzy_cache["admin_supplier_data"] = None
        logger.info("Fuzzy cache cleared")
    except ImportError:
        logger.warning("Could not clear fuzzy cache - module not available")
    
    # Clear DB supplier cache
    try:
        from facility import _db_supplier_cache
        with _db_supplier_cache['lock']:
            _db_supplier_cache['names'] = None
            _db_supplier_cache['supplier_data'] = None
        logger.info("DB supplier cache cleared")
    except ImportError:
        logger.warning("Could not clear DB supplier cache - module not available")
    
    # Clear JWKS cache
    try:
        import custom_global_middleware1
        custom_global_middleware1._jwks_cache = None
        logger.info("JWKS cache cleared")
    except ImportError:
        logger.warning("Could not clear JWKS cache - module not available")
    
    logger.info("All caches cleared successfully")


def extract_supplier_name_from_component(component, match_result=None):
    """Extract supplier name from multiple possible sources"""
    supplier_name = ""
    
    # Try component fields first
    if component.get("component_supplier"):
        supplier_name = component.get("component_supplier", "").strip()
    elif component.get("Component_supplier"):
        supplier_name = component.get("Component_supplier", "").strip()
    elif component.get("supplier_name"):
        supplier_name = component.get("supplier_name", "").strip()
    
    # Try match result fields as fallback
    if not supplier_name and match_result:
        selected = match_result.get("selected", {})
        supplier_name = (
            selected.get("supplier_name") or
            selected.get("supplier", {}).get("name") or
            ""
        ).strip()
    
    return supplier_name


#####component weight#####

# import openai
# import os
# from dotenv import load_dotenv

# # Load environment variables from .env file
# load_dotenv()

# # OPENAI_API_KEY from .env
# openai.api_key = os.getenv("OPENAI_API_KEY")

# # Accessory data 
# ACCESSORY_DATA = """Accessory\tAvg Value ( kg / piece)
# Hangtag, rPET\t0.084
# Hangtag, Kraft Paper\t0.243
# Label, polyester\t0.083
# Label, Conventional Cotton\t0.133
# Loop label \t0.001
# Badge, PU Leather\t0.414
# Hang tag\t0.002
# Care label\t0.001
# Elastic tape\t0.0056
# UPC stciker\t0.001
# Steel snap button\t0.00252
# Plastic tag pin\t0.000042
# Logo label\t0.4026"""

# accessory_map = {row.split('\t')[0].strip(): float(row.split('\t')[1].strip()) 
#                  for row in ACCESSORY_DATA.strip().split('\n')[1:]}

# def get_best_accessory_gpt(component_name):
#     prompt = f"""
#     You are given a component name: "{component_name}"
#     And here is the accessory data with Avg Value (kg/piece):
#     {ACCESSORY_DATA}

#     Your job: Select the most appropriate accessory name from the list
#     that best matches the component name. Return only the accessory name,
#     no explanation.
#     """

#     response = openai.ChatCompletion.create(
#         model="gpt-3.5-turbo",
#         messages=[
#             {"role": "system", "content": "You are a helpful assistant."},
#             {"role": "user", "content": prompt}
#         ],
#         temperature=0
#     )

#     return response.choices[0].message["content"].strip()


# def fill_component_weight_gpt(components):
#     for comp in components:
#         current_weight = comp.get("component_weight")

#         if current_weight in [None, "To Be Reviewed", ""]:
#             name = comp.get("component_name", "")
#             best_accessory = get_best_accessory_gpt(name)

#             if best_accessory in accessory_map:
#                 comp["component_weight"] = accessory_map[best_accessory]
#                 comp["component_weight_unit"] = "kg(s)"
#             else:
#                 comp["component_weight"] = "To Be Reviewed"

#     return components

import openai
import os
import random
from dotenv import load_dotenv

# Load environment variables
load_dotenv()
openai.api_key = os.getenv("OPENAI_API_KEY")

# AI weighting controls and circuit-breaker state
AI_WEIGHTING_ENABLED = os.getenv("ENABLE_AI_WEIGHTING", "true").lower() in ("1", "true", "yes")
AI_MAX_RETRIES = int(os.getenv("AI_MAX_RETRIES", "3"))
AI_BACKOFF_FACTOR = float(os.getenv("AI_BACKOFF_FACTOR", "2.0"))
AI_FAILURE_THRESHOLD = int(os.getenv("AI_FAILURE_THRESHOLD", "5"))
AI_COOLDOWN_SECONDS = int(os.getenv("AI_COOLDOWN_SECONDS", "300"))

# Module-level runtime state for a simple circuit breaker
_ai_failure_count = 0
_ai_disabled_until = 0

def _ai_allowed():
    """Return True if AI calls are allowed by config and circuit-breaker."""
    global _ai_disabled_until
    if not AI_WEIGHTING_ENABLED:
        return False
    if _ai_disabled_until and time.time() < _ai_disabled_until:
        return False
    return True

def _record_ai_failure():
    """Increment failure count and possibly open circuit."""
    global _ai_failure_count, _ai_disabled_until
    _ai_failure_count += 1
    logger.warning(f"OpenAI failure count incremented: {_ai_failure_count}")
    if _ai_failure_count >= AI_FAILURE_THRESHOLD:
        _ai_disabled_until = time.time() + AI_COOLDOWN_SECONDS
        logger.error(f"AI circuit opened for {AI_COOLDOWN_SECONDS}s due to repeated failures")

def _record_ai_success():
    """Reset failure counter on success."""
    global _ai_failure_count, _ai_disabled_until
    _ai_failure_count = 0
    _ai_disabled_until = 0

# Accessory Data
ACCESSORY_DATA = """Accessory\tAvg Value ( kg / piece)
Hangtag, rPET\t0.0025
Hangtag, Kraft Paper\t0.0025
Hangtag, Downfilling\t0.0025
Tag, pet woven\t0.0005
Hangtag, Cardboard + PE\t0.0025
Label, polyester\t0.0005
Label, Conventional Cotton\t0.0005
Loop label\t0.0005
Label, PP\t0.0005
Label, rPET\t0.0005
sewing thread, rPET\t0.005
sewing thread, PET\t0.005
sewing thread, Conventional Cotton\t0.005
sewing thread, recycled cotton\t0.005
Elastic Tape, nylon and elastane\t0.004
Elastic Tape, Polyester\t0.004
Tape woven, rPET\t0.0025
Tape, PET\t0.0025
Elastic Tape, rubber and Polyester\t0.004
Reflective Tape, Polyester\t0.0032
seam Tape, Polyester\t0.0034
D ring, Nylon 66\t0.0015
Plastic Stopper\t0.005
Nylon Stopper\t0.003
Zipper puller, Leather\t0.0018
Zipper puller, Silicone\t0.005
Cord, Polyester\t0.002
Cord, Conventional cotton and polyester\t0.0025
Cord, conventional cotton\t0.00245
Sticker Kraft Paper\t0.0016
Velcro, PET\t0.003
Badge, PU Leather\t0.004
Hook "& Eye, Nylon Spandex\t0.0005
Hook & Eye, Brass\t0.003
Cuff, Viscose Elastane and Nylon\t0.012
Brass Snap\t0.004
Buckle, HDPE\t0.0005
Buckle, Nylon 6\t0.006
Toggle, Polyester\t0.003
Key Clip, Brass + PU Leather\t0.015
Down Filling\t0.15
Hang tag\t0.002
Care label\t0.001
Elastic tape\t0.0056
UPC stciker\t0.001
Steel snap button\t0.00252
Plastic tag pin\t0.00015
Logo label\t0.0005"""

# Map accessory data for weights
accessory_map = {row.split('\t')[0].strip(): float(row.split('\t')[1].strip()) 
                 for row in ACCESSORY_DATA.strip().split('\n')[1:]}

# Updated GPT function with component_type and component_composition
def get_best_accessory_gpt(component_name, component_type, component_composition):
    prompt = f"""
    You are acting as a Life Cycle Assessment (LCA) Analyst.
    Your goal is to assign the correct accessory weight for a product component 
    if its weight is missing.

    Context:
    - The accessory list contains weights (kg/piece) for general accessories like labels, tags, tapes, etc.
    - Some component names may be for fabrics or main materials; ignore those if they clearly do not match accessories.
    - Your task is to find the most logical accessory from the list for each given component using name, type, and composition.

    Rules for selection:
    1. Look for semantic similarity between component_name, component_type, component_composition and accessory list names.
    2. Choose the accessory that best represents the component based on real-world usage.
    3. If nothing matches well, choose the closest possible accessory logically.
    4. Output ONLY the best matching accessory name, no explanation or extra text.

    Component Details:
    - Name: {component_name}
    - Type: {component_type}
    - Composition: {component_composition}

    Accessory List:
    {ACCESSORY_DATA}
    """

    # If AI is disabled by config or circuit-breaker, skip calling OpenAI
    if not _ai_allowed():
        logger.warning("AI weighting disabled or circuit open - skipping OpenAI call")
        return ""  # caller will handle missing mapping

    # Retry logic with exponential backoff and jitter
    attempt = 0
    last_err = None
    while attempt < AI_MAX_RETRIES:
        try:
            attempt += 1
            logger.debug(f"OpenAI call attempt {attempt} for component: {component_name}")
            response = openai.ChatCompletion.create(
                model="gpt-3.5-turbo",
                messages=[
                    {"role": "system", "content": "You are a helpful and accurate LCA analyst."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0,
                timeout=30
            )

            text = response.choices[0].message["content"].strip()
            _record_ai_success()
            return text

        except Exception as e:
            # Catch broad exceptions from openai library (network, rate limits, service unavailable)
            last_err = e
            logger.warning(f"OpenAI call failed on attempt {attempt}: {e}")
            _record_ai_failure()
            # if circuit opened, break early
            if not _ai_allowed():
                break
            # exponential backoff with small jitter
            backoff = (AI_BACKOFF_FACTOR ** (attempt - 1)) + random.uniform(0, 0.5)
            logger.info(f"Retrying OpenAI in {backoff:.1f}s")
            time.sleep(backoff)

    # All retries failed — log and return empty to indicate fallback
    logger.error(f"OpenAI unavailable after {AI_MAX_RETRIES} attempts: {last_err}")
    return ""

# Function to fill weights
def fill_component_weight_gpt(components):
    # If AI-based weighting is disabled entirely, mark missing weights as 'To Be Reviewed'
    if not AI_WEIGHTING_ENABLED:
        logger.info("AI weighting is disabled via configuration - skipping fill_component_weight_gpt")
        for comp in components:
            if comp.get("component_weight") in [None, "", "To Be Reviewed"]:
                comp["component_weight"] = "To Be Reviewed"
        return components

    # Process components but do not raise exceptions — return partial results
    for comp in components:
        try:
            current_weight = comp.get("component_weight")

            if current_weight in [None, "To Be Reviewed", ""]:
                name = comp.get("component_name", "")
                ctype = comp.get("component_type", "")
                compo = comp.get("component_composition", "")

                best_accessory = get_best_accessory_gpt(name, ctype, compo)

                if best_accessory and best_accessory in accessory_map:
                    comp["component_weight"] = accessory_map[best_accessory]
                    comp["component_weight_unit"] = "kg(s)"
                else:
                    # No mapping found or AI returned empty -> leave for human review
                    comp["component_weight"] = "To Be Reviewed"

        except Exception as e:
            # Catch-all so a single failure doesn't break the whole pipeline
            logger.error(f"Error while filling component weight for '{comp.get('component_name')}': {e}")
            comp["component_weight"] = "To Be Reviewed"

    return components