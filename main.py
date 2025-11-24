from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from uuid import uuid4
import traceback
from typing import List
from typing import Any, List , Dict, Optional
import logging
from fastapi import FastAPI, Request
from pydantic import BaseModel
from typing import Any, Dict, Optional
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware import Middleware
from Traverse_final_32 import build_process_output
from tree import process_bom_json
# from process_technology_name import process_dict
from req_context import set_company_id, reset_company_id  # NEW

from AI import make_selected_response_async
from AI import extract_category_names
from custom_global_middleware1 import GlobalGuardMiddleware
from fuzzy_functions import fuzzy_supplier_match_cached
from component_matching_client_library import match_components_with_client_library
from performance_monitor import PerformanceTimer, print_performance_report
# from component_matching_client_library import match_components_with_client_library
from component_matching_gs_library import match_components_with_gs_library
import datetime
from datetime import datetime
import asyncio
import numpy as np
import httpx, os
from BOM_lookup import run_bom_lookup
import asyncio, logging, traceback, os
from contextlib import suppress
from urllib.parse import urlparse
from webhook import send_webhook_async
import logging
logging.getLogger('faiss').setLevel(logging.ERROR)
from main_utils import CLIENT_SUPPLIER_THRESHOLD
from main_utils import get_cached_client_suppliers
from main_utils import (
    _parse_mass_to_kg,
    _excel_bytes_to_text_csv_or_xlsx,
    get_facility_module,
    fetch_suppliers_info_batch,
    _now_ms,
    build_webhook_headers_from_request,
    make_json_safe
)

from webhook import (
    send_webhook_async,
    send_webhook_sync,
    build_failure_payload,
    build_startup_shutdown_payload,
    build_service_webhook_headers,  # service-to-service headers (token)
)

from dotenv import load_dotenv



load_dotenv()
ALLOW_ORIGIN = os.getenv("ALLOW_ORIGIN")
ALLOW_ORIGINS = [origin.strip() for origin in ALLOW_ORIGIN.split(",") if origin.strip()]
# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('api_calls.log', mode='a', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Constants
MATCH_THRESHOLD = 0.35  # Lowered from 0.50 to 0.35 for better recall
# Canonical match status values used across the codebase
MATCH_STATUS_GS = "GREENSTORY_LIBRARY"
MATCH_STATUS_CLIENT = "CLIENT_LIBRARY"

def _now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"

def make_error(stage: str, exc: Exception, *, trace_id: str, include_stack: bool = True, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Create a consistent error payload that tells *which block* failed."""
    err: Dict[str, Any] = {
        "stage": stage,
        "type": type(exc).__name__,
        "message": str(exc),
        "trace_id": trace_id,
        "when": _now_iso(),
    }
    if include_stack:
        # Keep stack short to avoid huge payloads; expand if you like
        err["stack"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__, limit=8))
    if extra:
        err["context"] = extra
    return err

def make_failure_response(
    *,
    request_data,
    trace_id: str,
    stage: str,
    exc: Exception,
    partial: Optional[Dict[str, Any]] = None,
    http_status: int = 200,  # keep 200 to always "return" details in body; change to 500 if you prefer
) -> Any:
    error = make_error(stage, exc, trace_id=trace_id)
    # Normalize partial extracted payloads: if caller provided a legacy 'variants' list
    # convert it into the richer `product_variants_details` shape so downstream
    # webhooks always receive the new structure.
    normalized_partial = None
    if partial and isinstance(partial, dict):
        normalized_partial = dict(partial)
        # If partial already contains product_variants_details, keep as-is
        if 'product_variants_details' not in normalized_partial:
            if 'variants' in normalized_partial:
                normalized_partial['product_variants_details'] = {
                    'variants': normalized_partial.get('variants', []),
                    'attributes': []
                }
    else:
        normalized_partial = partial

    payload = {
        "webhook_url": getattr(request_data, "webhook_url", None),
        "pdf": {
            "url": getattr(getattr(request_data, "pdf", None), "url", None),
            "document_id": getattr(getattr(request_data, "pdf", None), "document_id", None),
        },
        "excel": {
            "url": getattr(getattr(request_data, "excel", None), "url", None) if getattr(request_data, "excel", None) else None,
            "document_id": getattr(getattr(request_data, "excel", None), "document_id", None) if getattr(request_data, "excel", None) else None,
        },
        "tracking_id": getattr(request_data, "tracking_id", None),
        "status": "failed",
        "error": error,
        "extracted_data": normalized_partial or {},
        "reason_of_failure": error,  # kept for backward compat with your structure
    }
    # If you want a non-200 status on failure, raise here instead of returning:
    # raise HTTPException(status_code=http_status, detail=payload)
    return payload

# --- Mass unit conversion helpers (keep self-contained to avoid circular imports) ---

# print("Importing client_library_api from sub_category_api.py")
# CORS Middleware
middleware = [
    Middleware(
        CORSMiddleware,
        allow_origins=ALLOW_ORIGINS,        
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"]
    )
    
]

# ----------------------- IMPORT GUARD (top-level) -----------------------
try:
    # risky imports here if any
    pass
except Exception as e:
    # event loop not up yet -> sync webhook with service headers
    send_webhook_sync(
        {
            "status": "import_failure",
            "error": {"type": e.__class__.__name__, "message": str(e)},
            "ts_ms": _now_ms(),
        },
        headers=build_service_webhook_headers(),
    )
    raise  # stop startup


# ----------------------- Lifespan (startup/shutdown) -----------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    # STARTUP
    try:
        # e.g. env checks / db connect / warmups â€¦
        await send_webhook_async(
            build_startup_shutdown_payload("startup", ok=True),
            headers=build_service_webhook_headers(),
        )
    except Exception as e:
        await send_webhook_async(
            build_startup_shutdown_payload(
                "startup", ok=False, detail=f"{e.__class__.__name__}: {e}"
            ),
            headers=build_service_webhook_headers(),
        )
        raise

    yield  # ----- app runs here -----

    # SHUTDOWN
    try:
        await send_webhook_async(
            build_startup_shutdown_payload("shutdown", ok=True),
            headers=build_service_webhook_headers(),
        )
    except Exception as e:
        # event loop may be going down -> sync fallback
        send_webhook_sync(
            build_startup_shutdown_payload(
                "shutdown", ok=False, detail=f"{e.__class__.__name__}: {e}"
            ),
            headers=build_service_webhook_headers(),
        )

app = FastAPI(middleware=middleware, lifespan=lifespan)

app.add_middleware(GlobalGuardMiddleware)

async def company_id_context_middleware(request: Request, call_next):
    # Ensure company_id is retrieved from request state and log if missing
    company_id = getattr(request.state, 'company_id', None)

    if company_id:
        logger.info(f"Using company_id: {company_id}")
        set_company_id(company_id)
    else:
        logger.warning("Company ID not found in the request state. Using default.")
        set_company_id(103)  # Fallback to default company_id 103

    # Optionally set company_id in environment variable for other processes
    os.environ['COMPANY_ID'] = str(company_id if company_id else 103)

    # Proceed with the request
    response = await call_next(request)
    return response
        
# ---------- EXCEPTION NORMALIZERS ----------
@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    # Include headers here too
    fwd_headers = build_webhook_headers_from_request(request)
    asyncio.create_task(
        send_webhook_async(
            build_failure_payload(
                request, {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "details": exc.errors(),
                    "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if exc.__traceback__ else None
                }
            ),
            headers=fwd_headers,
        )
    )
    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid request",
                "details": exc.errors(),
            }
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_handler(request: Request, exc: StarletteHTTPException):
    fwd_headers = build_webhook_headers_from_request(request)
    asyncio.create_task(
        send_webhook_async(
            build_failure_payload(
                request, {
                    "type": type(exc).__name__,
                    "message": str(exc.detail),
                    "status_code": exc.status_code,
                    "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if exc.__traceback__ else None
                }
            ),
            headers=fwd_headers,
        )
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}
        },
    )



class DocumentInfo(BaseModel):
    doc_type: str
    url: str
    document_id: str

class Category(BaseModel):
    category_id: int
    documents: List[DocumentInfo]

class NewBOMRequest(BaseModel):
    categories: List[Category]
    tracking_id: str
    webhook_url: str


async def fetch_bytes(url: str) -> bytes:
    async with httpx.AsyncClient(verify=False, timeout=60) as client:
        r = await client.get(url, follow_redirects=True)
        r.raise_for_status()
        return r.content  

def grams_to_kg(grams):
    """
    Convert grams to kilograms.

    Parameters:
        grams (float or int): The mass in grams.

    Returns:
        float: The mass in kilograms.
    """
    return grams / 1000

def determine_is_supplier_changes(match_result, original_supplier_id, match_source=None, was_fuzzy_matched=False):
    """
    Updated logic for determining is_supplier_changes:
    - If original match had supplier_id = False (no changes needed)
    - If original match had NO supplier_id = True (changes needed, even if fuzzy matching later found one)
    """
    
    # If the original match had a supplier_id, no changes needed
    if original_supplier_id:
        return False
    
    # If no original supplier_id, changes are needed regardless of fuzzy matching results
    return True


def is_supplier_from_admin(match_source):
    """
    Determine if a supplier is from the admin (GreenStory) based on match_source.
    Returns True if the supplier comes from GreenStory admin, False otherwise.
    """
    if not match_source:
        return False
    
    match_source_lower = str(match_source).lower()
    
    # Check for admin, greenstory, or GreenStory Library indicators
    admin_indicators = [
        'admin',
        'greenstory',
        'greenistory library',
        'gs_library',
        'admin_suppliers',
        'greenstory library'
    ]
    
    for indicator in admin_indicators:
        if indicator in match_source_lower:
            return True
    
    return False


def assign_supplier_data_to_result(result, supplier_id, supplier_name, facility_details, match_source):
    """
    Updated to preserve original supplier_id state for is_supplier_changes logic
    """
    if not result or not result.get("selected"):
        return result
    
    selected = result["selected"]
    
    # IMPORTANT: Capture the ORIGINAL supplier_id state before any modifications
    original_supplier_id = selected.get("supplier_id")
    
    # Check if this component went through fuzzy matching
    was_fuzzy_matched = ("fallback" in match_source.lower() if match_source else False)
    
    # Get the match score BEFORE removing it
    match_score = selected.get("match_score", 0.0)
    similarity_score = selected.get("similarity_score", match_score)
    
    # Calculate match percentage
    match_percentage = str(int(round(float(match_score) * 100)))
    
    # Determine library status - always one of the canonical values
    try:
        src = match_source or ""
        src_lower = src.lower()
    except Exception:
        src_lower = ""

    if "greenstory" in src_lower or "admin" in src_lower or "gs_" in src_lower or "gs" in src_lower:
        library_status = MATCH_STATUS_GS
    else:
        # Everything that is not clearly GreenStory is treated as client library
        library_status = MATCH_STATUS_CLIENT
    
    # UPDATED: Use original supplier_id state for is_supplier_changes logic
    is_supplier_changes = determine_is_supplier_changes(
        result, 
        original_supplier_id,  # Use ORIGINAL state, not current supplier_id
        match_source,
        was_fuzzy_matched
    )
    
    # Determine if supplier is from admin
    supplier_by_admin = is_supplier_from_admin(match_source)
        
    # Create supplier_info structure with UPDATED is_supplier_changes logic
    supplier_info = {
        "primary_supplier": {
            "selected": {
                "facility_details": facility_details if facility_details else [],
                "supplier_id": str(supplier_id) if supplier_id else None,  # Current supplier_id (may be from fuzzy matching)
                "is_supplier_changes": is_supplier_changes,  # Based on ORIGINAL state
                "supplier_by_admin": supplier_by_admin  # True if from admin (GreenStory), False otherwise
            },
            "matched_with": []
        },
        "secondary_suppliers": [],
        "match_status": {
            "match_percentage": match_percentage,
            "match_status": library_status
        }
    }
    
    # Assign supplier_info to selected
    selected["supplier_info"] = supplier_info
    
    # Update match_status at component level (canonical values)
    result["match_status"] = {
        "match_status": library_status,
        "percentage": round(float(similarity_score), 4)
    }
    
    # Remove processing fields from selected
    # Preserve match_score and similarity_score on `selected` so downstream
    # stages (library-comparison, stats, and supplier enrichment) can
    # reliably access the original similarity values. Only remove truly
    # temporary processing fields if present.
    selected.pop("match_rank", None)
    selected.pop("selection_reason", None)
    
    logger.info(f"Assigned supplier data: original_supplier_id={original_supplier_id}, "
                f"final_supplier_id={supplier_id}, "
                f"facility_details_count={len(facility_details) if facility_details else 0}, "
                f"is_supplier_changes={is_supplier_changes} (based on original state)")
    
    return result


def create_consistent_supplier_info(supplier_id, facility_details, match_percentage, match_status, original_supplier_id=None, match_result=None, fuzzy_matches=None, facility_details_map=None):
    """
    Updated to use original supplier_id state for is_supplier_changes logic
    Now accepts fuzzy_matches parameter to populate matched_with array with top 3 matches
    Now accepts facility_details_map to populate facility details for fuzzy matches
    Now includes supplier_by_admin field to indicate if supplier is from admin (GreenStory)
    """
    
    # CRITICAL: Always use original_supplier_id for is_supplier_changes logic
    # Normalize incoming match_status to canonical values
    norm_match_status = normalize_match_status(match_status)

    # If original_supplier_id is None, it means there was no original supplier_id
    is_supplier_changes = determine_is_supplier_changes(match_result, original_supplier_id, norm_match_status)
    
    # Determine if supplier is from admin based on match_status
    supplier_by_admin = is_supplier_from_admin(norm_match_status)
    
    # Initialize matched_with array
    matched_with = []
    
    # Populate matched_with with top 3 fuzzy matches if provided
    if fuzzy_matches and isinstance(fuzzy_matches, list):
        for idx, fuzzy_match in enumerate(fuzzy_matches[:3]):  # Top 3 matches only
            if isinstance(fuzzy_match, dict):
                # Get facility details for this fuzzy match supplier
                fuzzy_supplier_id = fuzzy_match.get("supplier_id")
                fuzzy_facility_details = []
                if fuzzy_supplier_id and facility_details_map:
                    fuzzy_facility_details = get_facility_details_for_supplier(fuzzy_supplier_id, facility_details_map)
                
                # Determine if this fuzzy match is from admin
                fuzzy_match_source = fuzzy_match.get("match_source", "")
                fuzzy_supplier_by_admin = is_supplier_from_admin(fuzzy_match_source)
                
                # Determine match_status from match_source: normalize to CLIENT_LIBRARY or GREENSTORY_LIBRARY
                fuzzy_match_status = "CLIENT_LIBRARY"  # Default
                if fuzzy_match_source and "GREENSTORY" in fuzzy_match_source.upper():
                    fuzzy_match_status = "GREENSTORY_LIBRARY"
                elif fuzzy_match_source and "CLIENT" in fuzzy_match_source.upper():
                    fuzzy_match_status = "CLIENT_LIBRARY"
                
                matched_with.append({
                    "supplier_id": fuzzy_supplier_id,
                    "supplier_name": fuzzy_match.get("supplier_name", ""),
                    "facility_details": fuzzy_facility_details,
                    "match_score": fuzzy_match.get("match_score", 0.0),
                    "rank": idx + 1,
                    "match_source": fuzzy_match.get("match_source", ""),
                    "match_status": fuzzy_match_status,
                    "supplier_by_admin": fuzzy_supplier_by_admin
                })
    # Extract any match-level info from match_result.selected to include inline
    sel_match_score = None
    sel_match_rank = None
    sel_match_source = None
    try:
        if match_result and isinstance(match_result, dict):
            sel = match_result.get('selected') if isinstance(match_result.get('selected'), dict) else {}
            sel_match_score = sel.get('match_score', None)
            # match_rank may be present on selected in some pipelines
            sel_match_rank = sel.get('match_rank', None)
            # Prefer top-level match_source if present on match_result
            sel_match_source = match_result.get('match_source') or sel.get('match_source') or None
    except Exception:
        sel_match_score = None
        sel_match_rank = None
        sel_match_source = None

    return {
        "primary_supplier": {
            "selected": {
                "facility_details": facility_details if facility_details else [],
                "supplier_id": str(supplier_id) if supplier_id else None,
                "is_supplier_changes": is_supplier_changes,
                "supplier_by_admin": supplier_by_admin,
                # Inline match metadata so consumers can read match_score/rank/source
                "match_score": sel_match_score,
                "match_rank": sel_match_rank,
                "match_source": sel_match_source
            },
            "matched_with": matched_with
        },
        "secondary_suppliers": [],
        "match_status": {
            "match_percentage": str(match_percentage),
            "match_status": norm_match_status
        }
    }

def determine_match_status(result, similarity_score):
    """Determine proper match status based on result quality"""
    if not result or not result.get("selected"):
        return "No Match"
    
    selected = result["selected"]
    has_supplier_id = bool(selected.get("supplier_id"))
    match_source = result.get("match_source", "")
    
    # If we have a supplier_id and reasonable similarity, it's a valid match
    if has_supplier_id and similarity_score >= 0.35:
        if "GreenStory" in match_source or "admin" in match_source.lower():
            return "GreenStory Library"
    
    # High similarity even without supplier_id
    if similarity_score >= 0.60:
        if "GreenStory" in match_source:
            return "GreenStory Library"
    
    return "No Match"


def normalize_match_status(raw_status):
    """Normalize various match status text into canonical values.

    Returns either MATCH_STATUS_GS or MATCH_STATUS_CLIENT.
    ONLY returns these two values - never defaults to something else.
    """
    if not raw_status:
        # Empty/None status should NOT default to CLIENT - it's an invalid state
        logger.warning("normalize_match_status called with empty status - this should not happen")
        return None

    try:
        s = str(raw_status).lower().strip()
    except Exception:
        logger.warning(f"normalize_match_status failed to convert to string: {raw_status}")
        return None

    # Only accept explicit match sources
    if "greenstory" in s or "green story" in s or "admin" in s or "gs" in s:
        return MATCH_STATUS_GS
    
    if "client" in s or "client_library" in s or "client api" in s:
        return MATCH_STATUS_CLIENT

    # If raw_status is already a canonical value, return as-is
    if raw_status == MATCH_STATUS_GS or raw_status == MATCH_STATUS_CLIENT:
        return raw_status
    
    # Any unrecognized status is invalid - do not default
    logger.warning(f"normalize_match_status received unrecognized status: '{raw_status}'")
    return None

def log_supplier_matching_debug(component_idx, supplier_name, match_result):
    """Enhanced debug logging for supplier matching"""
    logger.info(f"Component {component_idx} supplier matching debug:")
    logger.info(f"  - Extracted supplier: '{supplier_name}'")
    
    if match_result:
        selected = match_result.get("selected", {})
        supplier_id = selected.get("supplier_id")
        match_score = selected.get("match_score", 0)
        supplier_info = selected.get("supplier_info", {})
        
        logger.info(f"  - Match score: {match_score}")
        logger.info(f"  - Supplier ID: {supplier_id}")
        logger.info(f"  - Has supplier_info: {bool(supplier_info)}")
        
        if supplier_info:
            primary = supplier_info.get("primary_supplier", {}).get("selected", {})
            facility_count = len(primary.get("facility_details", []))
            logger.info(f"  - Facility details count: {facility_count}")
            logger.info(f"  - Is supplier changes: {primary.get('is_supplier_changes')}")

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

def normalize_supplier_name(name):
    """Enhanced supplier name normalization with better handling of variations"""
    if not name:
        return ""
    
    # Convert to lowercase and strip
    name = str(name).lower().strip()
    
    # Remove common business suffixes - expanded list
    suffixes = [
        'ltd', 'limited', 'corp', 'corporation', 'inc', 'incorporated', 
        'co', 'company', 'llc', 'llp', 'pvt', 'private', 'bv', 'b.v.',
        'gmbh', 'kg', 'ag', 'sa', 's.a.', 'srl', 's.r.l.', 'ltda',
        ]
    
    for suffix in suffixes:
        # Remove suffix with word boundaries
        import re
        pattern = rf'\b{re.escape(suffix)}\.?\b'
        name = re.sub(pattern, '', name, flags=re.IGNORECASE)
    
    # Remove extra whitespace and clean up
    name = re.sub(r'\s+', ' ', name).strip()
    
    # Remove trailing/leading punctuation
    name = re.sub(r'^[^\w]+|[^\w]+$', '', name)

    return name


def ensure_match_score_in_matched_with(enriched_results):
    """
    Ensure all matched_with components have valid match_score fields.
    This is a safety net to catch any missing scores.
    """
    if not enriched_results:
        return enriched_results
    # Facility module reference (use early so retries can access it)
    facility = get_facility_module()

    fixed_count = 0
    
    for idx, result in enumerate(enriched_results):
        if not result or not isinstance(result, dict):
            continue
            
        # Check matched_with array
        matched_with = result.get("matched_with", [])
        if not isinstance(matched_with, list):
            continue
            
        for match_idx, match_item in enumerate(matched_with):
            if not isinstance(match_item, dict):
                continue
                
            # Skip items that are just error messages
            if "message" in match_item:
                continue
                
            # Check if match_score is missing or invalid
            match_score = match_item.get("match_score")

            needs_fixing = False
            
            if match_score is None:
                needs_fixing = True
            elif not isinstance(match_score, (int, float)):
                needs_fixing = True
            else:
                try:
                    if np.isnan(match_score):
                        needs_fixing = True
                except (TypeError, ValueError):
                    needs_fixing = True
                    
            if needs_fixing:
                # Try to recover from similarity_score
                similarity_score = match_item.get("similarity_score", 0.0)
                if isinstance(similarity_score, (int, float)):
                    try:
                        if not np.isnan(similarity_score):
                            match_score = similarity_score
                        else:
                            match_score = 0.0
                    except (TypeError, ValueError):
                        match_score = similarity_score if isinstance(similarity_score, (int, float)) else 0.0
                else:
                    match_score = 0.0
                    
                logger.warning(f"Component {idx}, matched_with {match_idx}: Missing match_score, using fallback {match_score}")
                
                # Set the corrected score
                validated_score = float(max(0.0, min(1.0, match_score)))
                match_item["match_score"] = validated_score
                if "similarity_score" not in match_item or match_item["similarity_score"] is None:
                    match_item["similarity_score"] = validated_score
                
                fixed_count += 1
                logger.info(f"FIXED: Component {idx}, matched_with {match_idx} - restored match_score: {validated_score}")
    
    if fixed_count > 0:
        logger.info(f"Fixed {fixed_count} missing match_score entries in matched_with arrays")
    else:
        logger.info("All matched_with components already have valid match_score fields")
    
    return enriched_results


def fill_missing_similarity_scores_with_mean(enriched_results):
    """
    Fill null or 0 similarity scores with the mean similarity score from all valid scores.
    This applies to both selected components and matched_with components.
    """
    if not enriched_results:
        return enriched_results
    
    # Step 1: Collect all valid (non-zero, non-null) similarity scores
    valid_scores = []
    
    for result in enriched_results:
        if not result or not isinstance(result, dict):
            continue
            
        # Check selected component
        selected = result.get("selected", {})
        if isinstance(selected, dict):
            # Try match_score first, then similarity_score
            score = selected.get("match_score") or selected.get("similarity_score")
            if score is not None and isinstance(score, (int, float)):
                try:
                    if not np.isnan(score) and score > 0:
                        valid_scores.append(float(score))
                except (TypeError, ValueError):
                    pass
            
            # Also check match_status percentage
            match_status = result.get("match_status", {})
            if isinstance(match_status, dict):
                percentage = match_status.get("percentage")
                if percentage is not None and isinstance(percentage, (int, float)):
                    try:
                        if not np.isnan(percentage) and percentage > 0:
                            valid_scores.append(float(percentage))
                    except (TypeError, ValueError):
                        pass
        
        # Check matched_with components
        matched_with = result.get("matched_with", [])
        if isinstance(matched_with, list):
            for match_item in matched_with:
                if isinstance(match_item, dict) and "message" not in match_item:
                    score = match_item.get("match_score") or match_item.get("similarity_score")
                    if score is not None and isinstance(score, (int, float)):
                        try:
                            if not np.isnan(score) and score > 0:
                                valid_scores.append(float(score))
                        except (TypeError, ValueError):
                            pass
    
    # Step 2: Calculate mean of valid scores
    if not valid_scores:
        logger.warning("No valid similarity scores found to calculate mean")
        return enriched_results
    
    mean_score = sum(valid_scores) / len(valid_scores)
    logger.info(f"Calculated mean similarity score: {mean_score:.4f} from {len(valid_scores)} valid scores")
    
    # Step 3: Replace null or 0 scores with mean
    filled_count = 0
    
    for idx, result in enumerate(enriched_results):
        if not result or not isinstance(result, dict):
            continue
            
        # Fix selected component
        selected = result.get("selected", {})
        if isinstance(selected, dict):
            # Check and fix match_score
            if "match_score" in selected:
                score = selected["match_score"]
                if (score is None or 
                    (isinstance(score, (int, float)) and (score == 0 or (hasattr(score, '__iter__') and np.isnan(score))))):
                    selected["match_score"] = mean_score
                    filled_count += 1
                    logger.debug(f"Filled selected match_score for component {idx}: {mean_score:.4f}")
            
            # Check and fix similarity_score
            if "similarity_score" in selected:
                score = selected["similarity_score"]
                if (score is None or 
                    (isinstance(score, (int, float)) and (score == 0 or (hasattr(score, '__iter__') and np.isnan(score))))):
                    selected["similarity_score"] = mean_score
                    filled_count += 1
                    logger.debug(f"Filled selected similarity_score for component {idx}: {mean_score:.4f}")
        
        # Fix match_status percentage
        match_status = result.get("match_status", {})
        if isinstance(match_status, dict):
            percentage = match_status.get("percentage")
            if (percentage is None or 
                (isinstance(percentage, (int, float)) and (percentage == 0 or (hasattr(percentage, '__iter__') and np.isnan(percentage))))):
                result["match_status"]["percentage"] = mean_score
                filled_count += 1
                logger.debug(f"Filled match_status percentage for component {idx}: {mean_score:.4f}")
        
        # Fix matched_with components
        matched_with = result.get("matched_with", [])
        if isinstance(matched_with, list):
            for match_idx, match_item in enumerate(matched_with):
                if isinstance(match_item, dict) and "message" not in match_item:
                    # Check and fix match_score
                    if "match_score" in match_item:
                        score = match_item["match_score"]
                        if (score is None or 
                            (isinstance(score, (int, float)) and (score == 0 or (hasattr(score, '__iter__') and np.isnan(score))))):
                            match_item["match_score"] = mean_score
                            filled_count += 1
                            logger.debug(f"Filled matched_with match_score for component {idx}, match {match_idx}: {mean_score:.4f}")
                    
                    # Check and fix similarity_score
                    if "similarity_score" in match_item:
                        score = match_item["similarity_score"]
                        if (score is None or 
                            (isinstance(score, (int, float)) and (score == 0 or (hasattr(score, '__iter__') and np.isnan(score))))):
                            match_item["similarity_score"] = mean_score
                            filled_count += 1
                            logger.debug(f"Filled matched_with similarity_score for component {idx}, match {match_idx}: {mean_score:.4f}")
    
    if filled_count > 0:
        logger.info(f"Filled {filled_count} missing/null/zero similarity scores with mean: {mean_score:.4f}")
    else:
        logger.info("No missing/null/zero similarity scores found to fill")
    
    return enriched_results



async def ensure_facility_details_populated(enriched_results, all_supplier_ids=None, fetched_facility_ids=None):
    """
    Ensure ALL components with supplier_ids have facility details populated.
    This is a safety net to catch any missed facility data.
    """
    if not enriched_results:
        return enriched_results
    
    # AGGRESSIVE: Collect ALL supplier_ids and RE-FETCH if ANY are missing facilities
    missing_facility_supplier_ids = set()

    for result in enriched_results:
        if not result:
            continue

        # Check selected
        selected = result.get("selected") or {}
        if isinstance(selected, dict):
            supplier_info = selected.get("supplier_info")
            if isinstance(supplier_info, dict):
                primary = supplier_info.get("primary_supplier", {})
                sel_supplier = primary.get("selected", {})
                sid = sel_supplier.get("supplier_id")
                fac = sel_supplier.get("facility_details", [])
                if sid and (not fac or len(fac) == 0):
                    missing_facility_supplier_ids.add(str(sid).strip())
            else:
                # If supplier_info is missing, check for a top-level supplier_id
                sup_id_top = selected.get("supplier_id") or (selected.get("supplier") or {}).get("id")
                if sup_id_top:
                    # Treat missing supplier_info as missing facility details to ensure we fetch for this supplier
                    missing_facility_supplier_ids.add(str(sup_id_top).strip())
                    logger.error(f"CRITICAL: supplier_id {sid} has NO facility details")

        # Check matched_with
        for matched_comp in (result.get("matched_with") or []):
            if not isinstance(matched_comp, dict):
                continue
            m_info = matched_comp.get("supplier_info")
            if isinstance(m_info, dict):
                m_sel = m_info.get("primary_supplier", {}).get("selected", {})
                m_sid = m_sel.get("supplier_id")
                m_fac = m_sel.get("facility_details", [])
                if m_sid and (not m_fac or len(m_fac) == 0):
                    missing_facility_supplier_ids.add(str(m_sid).strip())

    # FORCE RE-FETCH for all missing (but skip IDs we've already tried)
    if missing_facility_supplier_ids:
        if fetched_facility_ids:
            missing_facility_supplier_ids = set(missing_facility_supplier_ids) - set(fetched_facility_ids)
        if not missing_facility_supplier_ids:
            logger.info("All missing facility IDs were already fetched previously; skipping emergency fetch")
            return enriched_results

        logger.error(f"FORCING RE-FETCH for {len(missing_facility_supplier_ids)} suppliers without facilities")
        facility = get_facility_module()
        try:
            missing_facility_map = await facility.get_facility_data_batch(list(missing_facility_supplier_ids))
            logger.info(f"Emergency fetch returned {len(missing_facility_map)} facility records")
            logger.debug(f"Emergency fetch keys sample: {list((missing_facility_map or {}).keys())[:20]}")

            # Retry / fallback: some facility modules may filter results (company_id) or
            # return keys as ints/strings inconsistently. Do a per-supplier retry for
            # any supplier that was requested but not present in the map, or present
            # but with empty facility lists. This handles flakiness observed in tests
            # where a later quick re-fetch succeeds.
            try:
                to_retry = []
                for sid in list(missing_facility_supplier_ids):
                    sid_norm = str(sid).strip()
                    present = False
                    if isinstance(missing_facility_map, dict):
                        # direct string key
                        if sid_norm in missing_facility_map:
                            # present but may be empty list
                            if missing_facility_map.get(sid_norm):
                                present = True
                        # integer key
                        try:
                            sid_int = int(sid_norm)
                            if sid_int in missing_facility_map and missing_facility_map.get(sid_int):
                                present = True
                        except Exception:
                            pass

                    if not present:
                        to_retry.append(sid_norm)

                if to_retry:
                    logger.info(f"Emergency fetch retry for {len(to_retry)} supplier ids: {to_retry[:10]}")
                    # Attempt batch retry for missing ids
                    try:
                        retry_map = await facility.get_facility_data_batch(list(to_retry))
                        # Merge any results back into missing_facility_map
                        if isinstance(retry_map, dict):
                            for k, v in retry_map.items():
                                missing_facility_map.setdefault(str(k).strip(), v)
                    except Exception:
                        logger.exception("Emergency fetch retry failed")

                    # For any still-missing suppliers, try supplier existence check and another fetch
                    still_missing = []
                    for sid in to_retry:
                        if str(sid).strip() not in (missing_facility_map or {}):
                            still_missing.append(sid)

                    if still_missing:
                        # Try get_supplier_data_batch to see if suppliers exist; then fetch facilities again
                        try:
                            if hasattr(facility, 'get_supplier_data_batch'):
                                supplier_info_map = await facility.get_supplier_data_batch(still_missing)
                                # If suppliers exist, try fetching facilities for those keys explicitly
                                present_ids = [str(k).strip() for k in (supplier_info_map or {}).keys()]
                                if present_ids:
                                    try:
                                        extra_map = await facility.get_facility_data_batch(present_ids)
                                        if isinstance(extra_map, dict):
                                            for k, v in extra_map.items():
                                                missing_facility_map.setdefault(str(k).strip(), v)
                                    except Exception:
                                        logger.exception("Emergency fetch (extra) failed")
                        except Exception:
                            logger.exception("Supplier existence check failed during emergency retry")
            except Exception:
                logger.exception("Unexpected error during emergency fetch retry logic")
            # Distinguish missing keys vs keys with zero facilities
            absent_keys = []
            zero_facility_keys = []
            for sid in missing_facility_supplier_ids:
                if sid in missing_facility_map:
                    if not missing_facility_map[sid]:
                        zero_facility_keys.append(sid)
                        logger.info(f"Supplier {sid} exists but has ZERO facilities in DB")
                else:
                    absent_keys.append(sid)
                    logger.error(f"Supplier {sid} NOT IN RESPONSE - fetch may have failed")

            # APPLY immediately (use whatever map we have; graceful degradation)
            for result in enriched_results:
                if not result:
                    continue

                # PRIMARY
                selected = result.get("selected") or {}
                if isinstance(selected, dict):
                    supplier_info = selected.get("supplier_info") if isinstance(selected.get("supplier_info"), dict) else None
                    if supplier_info:
                        primary = supplier_info.get("primary_supplier", {})
                        sel = primary.get("selected", {}) if isinstance(primary.get("selected"), dict) else {}
                        sup_id = sel.get("supplier_id")
                        cur_fac = sel.get("facility_details", [])
                        if sup_id and (not cur_fac or len(cur_fac) == 0):
                            fac_details = get_facility_details_for_supplier(sup_id, missing_facility_map)
                            # Fallback: if batch map didn't contain this supplier (or returned empty),
                            # try a direct single-ID fetch as a last-resort rescue. This handles
                            # intermittent DB filtering or key-type mismatches.
                            if not fac_details:
                                try:
                                    logger.info(f"Per-supplier emergency fetch for supplier_id={sup_id}")
                                    single_map = await facility.get_facility_data_batch([str(sup_id)])
                                    fac_details = get_facility_details_for_supplier(sup_id, single_map)
                                except Exception:
                                    logger.exception(f"Per-supplier emergency fetch failed for supplier_id={sup_id}")
                            sel["facility_details"] = fac_details
                            logger.info(f"EMERGENCY FIX: Added {len(fac_details)} facility details for supplier_id {sup_id}")
                    else:
                        sup_id = selected.get("supplier_id") or (selected.get("supplier") or {}).get("id")
                        if sup_id:
                            fac_details = get_facility_details_for_supplier(sup_id, missing_facility_map)
                            selected["supplier_info"] = {
                                "primary_supplier": {"selected": {
                                    "facility_details": fac_details,
                                    "supplier_id": sup_id,
                                    "is_supplier_changes": True,
                                    "supplier_by_admin": False
                                }},
                                "secondary_suppliers": []
                            }
                            logger.info(f"EMERGENCY FIX (fallback): Added {len(fac_details)} facility details for supplier_id {sup_id}")

                # MATCHED_WITH
                matched_with = result.get("matched_with") or []
                for matched_comp in matched_with:
                    if not isinstance(matched_comp, dict):
                        continue
                    m_supplier_info = matched_comp.get("supplier_info") if isinstance(matched_comp.get("supplier_info"), dict) else None
                    if m_supplier_info:
                        m_primary = m_supplier_info.get("primary_supplier", {})
                        m_selected = m_primary.get("selected", {}) if isinstance(m_primary.get("selected"), dict) else {}
                        m_id = m_selected.get("supplier_id")
                        m_cur = m_selected.get("facility_details", [])
                        if m_id and (not m_cur or len(m_cur) == 0):
                            m_fac = get_facility_details_for_supplier(m_id, missing_facility_map)
                            m_selected["facility_details"] = m_fac
                            logger.info(f"EMERGENCY FIX: Added {len(m_fac)} facility details for matched supplier_id {m_id}")
                    else:
                        m_id = matched_comp.get("supplier_id") or (matched_comp.get("supplier") or {}).get("id")
                        if m_id:
                            m_fac = get_facility_details_for_supplier(m_id, missing_facility_map)
                            matched_comp["supplier_info"] = {
                                "primary_supplier": {"selected": {
                                    "facility_details": m_fac,
                                    "supplier_id": m_id,
                                    "is_supplier_changes": True,
                                    "supplier_by_admin": False
                                }},
                                "secondary_suppliers": []
                            }
                            logger.info(f"EMERGENCY FIX (fallback): Added {len(m_fac)} facility details for matched supplier_id {m_id}")
        except Exception as e:
            logger.error(f"EMERGENCY FACILITY FETCH FAILED: {e}")
            logger.warning("Continuing with empty facility details for affected suppliers (graceful degradation)")
            # Don't raise - continue processing with whatever data we have

    # FINAL ATTEMPT: For any suppliers still missing facility details, try per-supplier fetches
    try:
        still_missing = []
        for result in enriched_results:
            if not result:
                continue
            selected = result.get("selected") or {}
            if isinstance(selected, dict):
                supplier_info = selected.get("supplier_info") if isinstance(selected.get("supplier_info"), dict) else None
                if supplier_info:
                    primary = supplier_info.get("primary_supplier", {})
                    sel = primary.get("selected", {}) if isinstance(primary.get("selected"), dict) else {}
                    sup_id = sel.get("supplier_id")
                    fac = sel.get("facility_details", [])
                    if sup_id and (not fac or len(fac) == 0):
                        still_missing.append(str(sup_id).strip())

        if still_missing:
            logger.info(f"FINAL ATTEMPT: Trying per-supplier fetch for {len(still_missing)} missing suppliers")
            for sid in still_missing:
                # Try up to 3 rapid retries to handle transient DB/filter issues
                for attempt in range(1, 4):
                    try:
                        logger.debug(f"FINAL ATTEMPT: fetching supplier {sid}, attempt {attempt}")
                        single_map = await facility.get_facility_data_batch([str(sid)])
                        if single_map:
                            populated = False
                            for result in enriched_results:
                                if not result:
                                    continue
                                selected = result.get("selected") or {}
                                supplier_info = selected.get("supplier_info") if isinstance(selected.get("supplier_info"), dict) else None
                                if supplier_info:
                                    primary = supplier_info.get("primary_supplier", {})
                                    sel = primary.get("selected", {}) if isinstance(primary.get("selected"), dict) else {}
                                    if str(sel.get("supplier_id")) == str(sid):
                                        fac_details = get_facility_details_for_supplier(sid, single_map)
                                        if fac_details:
                                            sel["facility_details"] = fac_details
                                            logger.info(f"FINAL ATTEMPT: Populated facilities for supplier {sid} with {len(fac_details)} entries on attempt {attempt}")
                                            populated = True
                            if populated:
                                break
                        # If not populated, wait a short moment before retry
                        await asyncio.sleep(0.25)
                    except Exception:
                        logger.exception(f"FINAL ATTEMPT: per-supplier fetch failed for {sid} on attempt {attempt}")
                        await asyncio.sleep(0.25)
    except Exception:
        logger.exception("FINAL ATTEMPT: unexpected error while performing final per-supplier facility fetches")

    return enriched_results

def final_facility_sanity_check(enriched_results):
    """
    FINAL SANITY CHECK: Count and log components with empty facility_details
    This is a read-only check that doesn't attempt to fix anything.
    """
    if not enriched_results:
        logger.warning("FINAL SANITY CHECK: No enriched results to check")
        return

    empty_facility_count = 0
    total_components = len(enriched_results)
    components_with_suppliers = 0

    for idx, result in enumerate(enriched_results):
        if not result or not isinstance(result, dict):
            continue

        selected = result.get("selected", {})
        if not selected or not isinstance(selected, dict):
            continue

        supplier_info = selected.get("supplier_info", {})
        if not supplier_info or not isinstance(supplier_info, dict):
            continue

        primary_supplier = supplier_info.get("primary_supplier", {})
        if not primary_supplier or not isinstance(primary_supplier, dict):
            continue

        selected_supplier = primary_supplier.get("selected", {})
        if not selected_supplier or not isinstance(selected_supplier, dict):
            continue

        supplier_id = selected_supplier.get("supplier_id")
        facility_details = selected_supplier.get("facility_details", [])

        if supplier_id:
            components_with_suppliers += 1
            if not facility_details or len(facility_details) == 0:
                empty_facility_count += 1
                component_name = result.get("extracted", {}).get("Component Name", "Unknown") if isinstance(result.get("extracted"), dict) else "Unknown"
                logger.warning(f"FINAL SANITY CHECK: Component {idx} ('{component_name}') has supplier_id={supplier_id} but EMPTY facility_details")

    empty_rate = (empty_facility_count / components_with_suppliers * 100) if components_with_suppliers > 0 else 0

    logger.info("=== FINAL FACILITY SANITY CHECK RESULTS ===")
    logger.info(f"Total components processed: {total_components}")
    logger.info(f"Components with suppliers: {components_with_suppliers}")
    logger.info(f"Components with empty facility_details: {empty_facility_count}")
    logger.info(f"Empty facility rate: {empty_rate:.2f}%")

    if empty_facility_count == 0:
        logger.info("SUCCESS: All components with suppliers have populated facility_details")
    else:
        logger.error(f"FAILURE: {empty_facility_count} components still have empty facility_details")
        if empty_rate > 1.0:
            logger.error(f"CRITICAL: Empty facility rate ({empty_rate:.2f}%) exceeds 1% threshold")
        elif empty_rate > 0:
            logger.warning(f"Empty facility rate ({empty_rate:.2f}%) is above 0% but below 1%")

async def validate_and_fix_missing_facilities(enriched_results, request=None, client_suppliers_full=None):
    """
    COMPREHENSIVE VALIDATION AND FIXING OF MISSING FACILITY DETAILS
    Uses fallback hierarchy: matched_with swap -> most recurring supplier -> DB fetch -> minimal fallback
    """
    if not enriched_results:
        return enriched_results

    logger.info("Starting comprehensive facility validation and fixing...")

    # Get facility module and company_id
    facility = get_facility_module()
    company_id = None
    if request and hasattr(request, 'state') and hasattr(request.state, 'company_id'):
        company_id = request.state.company_id

    # STEP 1: Build most recurring supplier index for fallback
    supplier_occurrence_map = {}
    for res in enriched_results:
        if not isinstance(res, dict):
            continue

        sel = res.get("selected") or {}
        si = sel.get("supplier_info") if isinstance(sel.get("supplier_info"), dict) else None
        prim = si.get("primary_supplier", {}).get("selected", {}) if si else {}
        prim_id = prim.get("supplier_id")
        prim_fac = prim.get("facility_details") or []

        if prim_id and prim_fac and len(prim_fac) > 0:
            if prim_id not in supplier_occurrence_map:
                supplier_occurrence_map[prim_id] = {
                    "count": 0,
                    "facilities": prim_fac,
                    "name": prim_fac[0].get("name", "") if prim_fac else "",
                    "total_score": 0.0
                }
            supplier_occurrence_map[prim_id]["count"] += 1
            score = sel.get("match_score") or sel.get("similarity_score") or 0.0
            try:
                if not np.isnan(score):
                    supplier_occurrence_map[prim_id]["total_score"] += float(score)
            except Exception:
                pass

    # Identify most recurring supplier
    most_recurring_supplier = None
    if supplier_occurrence_map:
        sorted_suppliers = sorted(
            supplier_occurrence_map.items(),
            key=lambda x: (x[1]["count"], x[1]["total_score"] / max(1, x[1]["count"])),
            reverse=True
        )
        most_recurring_supplier_id = sorted_suppliers[0][0]
        most_recurring_supplier = {
            "supplier_id": most_recurring_supplier_id,
            "facilities": sorted_suppliers[0][1]["facilities"],
            "count": sorted_suppliers[0][1]["count"],
            "avg_score": sorted_suppliers[0][1]["total_score"] / max(1, sorted_suppliers[0][1]["count"]),
            "name": sorted_suppliers[0][1]["name"]
        }
        logger.info(f"Most recurring supplier: {most_recurring_supplier_id} (occurs {most_recurring_supplier['count']} times)")

    # STEP 2: Process each component with comprehensive validation
    validation_stats = {
        "total_components": len(enriched_results),
        "already_have_facilities": 0,
        "fixed_via_matched_with_swap": 0,
        "fixed_via_recurring_supplier": 0,
        "fixed_via_db_fetch": 0,
        "unfixable_components": 0
    }

    for idx, res in enumerate(enriched_results):
        if not isinstance(res, dict):
            continue

        sel = res.get("selected") or {}
        si = sel.get("supplier_info") if isinstance(sel.get("supplier_info"), dict) else None
        prim = si.get("primary_supplier", {}).get("selected", {}) if si else {}
        current_supplier_id = prim.get("supplier_id")
        current_facilities = prim.get("facility_details") or []
        # Ensure matched_with is available for quick-copy attempts
        matched_with = res.get("matched_with") or []

        # CONDITION 1: Already has facilities - preserve quality
        if current_supplier_id and current_facilities and len(current_facilities) > 0:
            validation_stats["already_have_facilities"] += 1
            continue

        logger.info(f"Component {idx}: Missing facilities for supplier_id={current_supplier_id}, attempting fixes...")

        # QUICK FIX: Try to populate selected's facilities safely.
        # Rule: Do NOT assign facility_details that belong to a different supplier_id to the current supplier.
        # Steps:
        # 1) If any matched_with entry has the same supplier_id and has facilities, copy them.
        # 2) Otherwise, attempt an immediate DB fetch for the current_supplier_id.
        # 3) If still empty, allow later matched_with swap logic to replace the supplier (preserving integrity).
        if current_supplier_id and (not current_facilities or len(current_facilities) == 0):
            # 1) Copy from matched_with: copy BOTH supplier_id and facility_details together (never just one)
            copied = False
            for mw in (matched_with or []):
                try:
                    if not isinstance(mw, dict) or 'message' in mw:
                        continue
                    mw_si = mw.get('supplier_info') if isinstance(mw.get('supplier_info'), dict) else None
                    mw_prim = mw_si.get('primary_supplier', {}).get('selected', {}) if mw_si else {}
                    mw_fac = mw_prim.get('facility_details') or []
                    mw_sid = mw_prim.get('supplier_id') or mw.get('supplier_id')
                    # If matched_with has facilities, copy supplier_id + facilities together
                    if mw_sid and mw_fac and len(mw_fac) > 0:
                        chosen_fac = mw_fac
                    else:
                        # Try to fetch facilities for this matched_with supplier id from the DB
                        chosen_fac = []
                        try:
                            if mw_sid:
                                fetched_map = await facility.get_facility_data_batch([str(mw_sid)])
                                chosen_fac = fetched_map.get(str(mw_sid).strip(), []) if isinstance(fetched_map, dict) else []
                        except Exception:
                            chosen_fac = []

                    if mw_sid and chosen_fac and len(chosen_fac) > 0:
                        prim['facility_details'] = [dict(x) for x in chosen_fac]
                        prim['supplier_id'] = mw_sid
                        # Also update the top-level selected supplier_id
                        try:
                            sel['supplier_id'] = mw_sid
                        except Exception:
                            pass
                        # Mark as supplier changes because both id and facilities came from matched_with
                        try:
                            prim['is_supplier_changes'] = True
                        except Exception:
                            pass
                        # Propagate supplier_by_admin from matched_with if available
                        try:
                            mw_supplier_by_admin = mw_prim.get('supplier_by_admin')
                            if mw_supplier_by_admin is not None:
                                prim['supplier_by_admin'] = mw_supplier_by_admin
                        except Exception:
                            pass
                        # Marker to avoid later swaps replacing this assignment
                        sel['_facilities_populated_via_copy'] = True
                        validation_stats.setdefault('fixed_via_matched_with_copy', 0)
                        validation_stats['fixed_via_matched_with_copy'] += 1
                        logger.info(f"Component {idx}: COPIED supplier_id+facility_details into selected from matched_with supplier {mw_sid}")
                        copied = True
                        break
                except Exception:
                    logger.exception(f"Component {idx}: Failed attempting to copy facilities from matched_with")

            # 2) Immediate DB fetch for the current supplier_id if nothing copied
            if not copied:
                try:
                    db_fac_map = await facility.get_facility_data_batch([str(current_supplier_id)])
                    db_facilities = db_fac_map.get(str(current_supplier_id).strip(), []) if isinstance(db_fac_map, dict) else []
                    if db_facilities and len(db_facilities) > 0:
                        transformed = []
                        for fac_item in db_facilities:
                            transformed.append({
                                "id": str(fac_item.get("id", "")),
                                "name": fac_item.get("name", ""),
                                "address": fac_item.get("address", {}),
                                "supplier_id": fac_item.get("supplier_id", 0)
                            })
                        prim['facility_details'] = transformed
                        validation_stats.setdefault('fixed_via_db_fetch_immediate', 0)
                        validation_stats['fixed_via_db_fetch_immediate'] += 1
                        logger.info(f"Component {idx}: IMMEDIATE DB fetch populated facilities for supplier {current_supplier_id}")
                except Exception as e:
                    logger.exception(f"Component {idx}: Immediate DB fetch failed: {e}")

        # Re-evaluate current_facilities after attempted copy
        current_facilities = prim.get('facility_details') or []
        if current_supplier_id and current_facilities and len(current_facilities) > 0:
            validation_stats["already_have_facilities"] += 1
            continue

        # CONDITION 2: Try matched_with swap (best quality fallback)
        matched_with = res.get("matched_with") or []
        swapped = False
        # Skip swapping if we've already populated facilities via copy
        if not sel.get('_facilities_populated_via_copy'):
            for mw in matched_with:
                if not isinstance(mw, dict) or "message" in mw:
                    continue

                mw_si = mw.get("supplier_info") if isinstance(mw.get("supplier_info"), dict) else None
                mw_prim = mw_si.get("primary_supplier", {}).get("selected", {}) if mw_si else {}
                mw_supplier_id = mw_prim.get("supplier_id")
                mw_facilities = mw_prim.get("facility_details") or []

                if mw_supplier_id and mw_facilities and len(mw_facilities) > 0:
                    # Swap to this matched_with supplier
                    sel["supplier_info"] = mw_si
                    sel["supplier_id"] = mw_supplier_id
                    res["selected"] = sel
                    enriched_results[idx] = res
                    validation_stats["fixed_via_matched_with_swap"] += 1
                    logger.info(f"Component {idx}: FIXED via matched_with swap - supplier_id={mw_supplier_id} with {len(mw_facilities)} facilities")
                    swapped = True
                    break

        # If not swapped/copied, try recurring supplier fallback and DB fetch
        if not swapped:
            # CONDITION 3: Try most recurring supplier fallback
            if most_recurring_supplier:
                recurring_supplier_info = {
                    "primary_supplier": {
                        "selected": {
                            "facility_details": most_recurring_supplier["facilities"],
                            "supplier_id": most_recurring_supplier["supplier_id"],
                            "is_supplier_changes": True,
                            "supplier_by_admin": False
                        },
                        "matched_with": []
                    },
                    "secondary_suppliers": [],
                    "match_status": {
                        "match_percentage": "0",
                        "match_status": MATCH_STATUS_GS
                    }
                }
                sel["supplier_info"] = recurring_supplier_info
                sel["supplier_id"] = most_recurring_supplier["supplier_id"]
                res["selected"] = sel
                enriched_results[idx] = res
                validation_stats["fixed_via_recurring_supplier"] += 1
                logger.info(f"Component {idx}: FIXED via recurring supplier - supplier_id={most_recurring_supplier['supplier_id']} with {len(most_recurring_supplier['facilities'])} facilities")
                continue

            # CONDITION 4: Try DB direct fetch as last resort
            fallback_supplier_ids = []
            if current_supplier_id:
                fallback_supplier_ids.append(str(current_supplier_id))

            # Add any supplier_ids from matched_with
            for mw in matched_with:
                if isinstance(mw, dict) and "message" not in mw:
                    mw_si = mw.get("supplier_info") if isinstance(mw.get("supplier_info"), dict) else None
                    mw_prim = mw_si.get("primary_supplier", {}).get("selected", {}) if mw_si else {}
                    mw_id = mw_prim.get("supplier_id")
                    if mw_id:
                        fallback_supplier_ids.append(str(mw_id))

            if fallback_supplier_ids:
                try:
                    db_facility_map = await facility.get_facility_data_batch(list(set(fallback_supplier_ids)))
                    for sid in fallback_supplier_ids:
                        db_facilities = db_facility_map.get(str(sid).strip(), [])
                        if db_facilities and len(db_facilities) > 0:
                            transformed_facilities = []
                            for fac_item in db_facilities:
                                transformed_facilities.append({
                                    "id": str(fac_item.get("id", "")),
                                    "created_at": str(fac_item.get("created_at", "")),
                                    "modified_at": str(fac_item.get("modified_at", "")),
                                    "name": fac_item.get("name", ""),
                                    "type_ids": str(fac_item.get("type_id", "")),
                                    "process": fac_item.get("process", []),
                                    "address": fac_item.get("address", {}),
                                    "sustainability_source": fac_item.get("sustainability_source", ""),
                                    "active": str(fac_item.get("active", "")),
                                    "supplier_id": fac_item.get("supplier_id", 0),
                                    "verify_status": fac_item.get("verify_status", "")
                                })

                            db_fallback_supplier_info = {
                                "primary_supplier": {
                                    "selected": {
                                        "facility_details": transformed_facilities,
                                        "supplier_id": sid,
                                        "is_supplier_changes": True,
                                        "supplier_by_admin": False
                                    },
                                    "matched_with": []
                                },
                                "secondary_suppliers": [],
                                "match_status": {
                                    "match_percentage": "0",
                                    "match_status": MATCH_STATUS_GS
                                }
                            }

                            sel["supplier_info"] = db_fallback_supplier_info
                            sel["supplier_id"] = sid
                            res["selected"] = sel
                            enriched_results[idx] = res
                            validation_stats["fixed_via_db_fetch"] += 1
                            logger.info(f"Component {idx}: FIXED via DB fetch - supplier_id={sid} with {len(transformed_facilities)} facilities")
                            break
                    else:
                        # No facilities found in DB for any supplier_id
                        validation_stats["unfixable_components"] += 1
                        logger.error(f"Component {idx}: UNFIXABLE - no facilities found in DB for supplier_ids: {fallback_supplier_ids}")
                except Exception as e:
                    validation_stats["unfixable_components"] += 1
                    logger.error(f"Component {idx}: DB fetch failed: {e}")
            else:
                validation_stats["unfixable_components"] += 1
                logger.error(f"Component {idx}: UNFIXABLE - no supplier_ids available for facility lookup")

    # Log final validation statistics
    logger.info("COMPREHENSIVE FACILITY VALIDATION COMPLETE:")
    logger.info(f"  Total components: {validation_stats['total_components']}")
    logger.info(f"  Already had facilities: {validation_stats['already_have_facilities']}")
    logger.info(f"  Fixed via matched_with swap: {validation_stats['fixed_via_matched_with_swap']}")
    logger.info(f"  Fixed via recurring supplier: {validation_stats['fixed_via_recurring_supplier']}")
    logger.info(f"  Fixed via DB fetch: {validation_stats['fixed_via_db_fetch']}")
    logger.info(f"  Unfixable components: {validation_stats['unfixable_components']}")

    empty_facility_count = sum(1 for res in enriched_results
                              if isinstance(res, dict) and res.get("selected") and
                              res["selected"].get("supplier_info", {}).get("primary_supplier", {}).get("selected", {}).get("facility_details", []) == [])

    logger.info(f"FINAL RESULT: {empty_facility_count} components still have empty facility_details")

    return enriched_results

async def enrich_supplier_info_for_components(components, match_results, gs_match_results=None, request=None, client_suppliers_full=None):
    """
    ENHANCED FLOW with matched_with supplier population AND individual supplier_info for each matched component:
    1. Client component matches with supplier_id -> use supplier_id to get supplier data -> then facility data
    2. GreenStory component matches AND client matches with NULL supplier_id -> fuzzy match against suppliers
    3. Populate matched_with array with supplier matches for top 3 component matches
    4. Each matched_with component gets its own supplier_info structure
    """
    
    logger.info("Starting ENHANCED supplier enrichment flow with individual matched_with supplier_info...")

    # Get company_id from request for cross-company restriction
    company_id = None
    if request and hasattr(request, 'state') and hasattr(request.state, 'company_id'):
        company_id = request.state.company_id
        # breakpoint()
    
    logger.info(f"Processing with company_id: {company_id}")

    # Track processing for each component
    component_processing = []

    # Track which supplier IDs we've already fetched facilities for (avoid duplicate fetches)
    fetched_facility_ids = set()
    
    for idx, (component, match_result) in enumerate(zip(components, match_results)):
        processing_info = {
            "component_idx": idx,
            "supplier_id": None,
            "supplier_name": "",
            "processing_type": "none",
            "match_source": "",
            "matched_with_components": []  # Store full component match info for matched_with
        }
        
        if match_result and match_result.get("selected"):
            selected = match_result["selected"]
            
            # Extract supplier info from match
            supplier_id = selected.get("supplier_id")
            
            # IMPORTANT: For fuzzy matching, prioritize the EXTRACTED supplier name (from BOM)
            # over the matched component's supplier name (from library).
            # The matched supplier_name is just the component template name and won't match real suppliers
            extracted_supplier = (
                component.get("component_supplier") or
                component.get("Component_supplier") or
                ""
            ).strip()
            
            # Use extracted supplier for fuzzy matching, fallback to selected supplier_name if needed
            supplier_name = (
                extracted_supplier or
                selected.get("supplier_name") or
                selected.get("supplier", {}).get("name") or
                ""
            ).strip()
            
            processing_info["supplier_name"] = supplier_name
            # TRACK ORIGINAL STATE: Capture original supplier_id before any modifications
            original_supplier_id = supplier_id
            processing_info["original_supplier_id"] = original_supplier_id
            # CASE 1: Client component match with supplier_id -> use directly
            if supplier_id:
                processing_info["supplier_id"] = supplier_id
                processing_info["processing_type"] = "direct_supplier_id"
                processing_info["match_source"] = match_result.get("match_source", "")
                logger.info(f"Component {idx}: Direct supplier_id path - {supplier_id}")
            
            # CASE 2: GreenStory match OR client match with NULL supplier_id -> fuzzy match
            elif supplier_name:
                processing_info["processing_type"] = "fuzzy_match"
                processing_info["match_source"] = match_result.get("match_source", "")
                logger.info(f"Component {idx}: Fuzzy match path - '{supplier_name}' (extracted: '{extracted_supplier}', normalized: '{normalize_supplier_name(supplier_name)}')")
            
            else:
                logger.warning(f"Component {idx}: No supplier info available")
        
        # NEW: Process matched_with array for component matches WITH supplier info
        matched_with = match_result.get("matched_with", []) if match_result else []
        for match_idx, match_item in enumerate(matched_with[:3]):  # Top 3 matches only
            if isinstance(match_item, dict) and "message" not in match_item:
                match_supplier_id = match_item.get("supplier_id")
                match_supplier_name = (
                    match_item.get("supplier_name") or
                    match_item.get("supplier", {}).get("name") or
                    ""
                ).strip()
                
                # Store complete component match info for supplier_info population
                component_match_info = {
                    "match_rank": match_idx + 1,
                    "match_score": match_item.get("match_score", 0.0),
                    "component_data": match_item.copy(),  # Full component match
                    "supplier_id": match_supplier_id,
                    "supplier_name": match_supplier_name,
                }
                processing_info["matched_with_components"].append(component_match_info)
        
        component_processing.append(processing_info)

    # PHASE 1: Collect ALL supplier_ids from direct matches first
    direct_supplier_ids = set()

    # Direct supplier_ids from primary matches only
    for proc_info in component_processing:
        if proc_info["supplier_id"]:
            direct_supplier_ids.add(str(proc_info["supplier_id"]).strip())

    validated_supplier_data = {}
    facility_details_map = {}

    # PHASE 1A: Fetch facilities for direct match supplier IDs
    if direct_supplier_ids:
        logger.info(f"PHASE 1A: Validating {len(direct_supplier_ids)} direct supplier IDs")
        facility = get_facility_module()

        # Validate suppliers (respect company filter). Keep validated keys only.
        if company_id:
            validated_supplier_data = await facility.get_supplier_data_batch_with_company_filter(
                list(direct_supplier_ids), company_id
            )
        else:
            validated_supplier_data = await facility.get_supplier_data_batch(list(direct_supplier_ids))

        validated_ids = set([str(k).strip() for k in list(validated_supplier_data.keys())])
        logger.info(f"PHASE 1A: {len(validated_ids)} direct supplier IDs validated for facility fetch")

        # Defensive logging: show sample of sent IDs and (later) received keys
        sample_sent = list(direct_supplier_ids)[:5]
        logger.info(f"PHASE 1A: Sent IDs (sample): {sample_sent}")

        # Fetch facility details only for validated IDs
        try:
            if validated_ids:
                facility_details_map = await facility.get_facility_data_batch(list(validated_ids))
                # Defensive logging: show a sample of received keys and types
                try:
                    sample_recv = list(facility_details_map.keys())[:5]
                except Exception:
                    sample_recv = []
                logger.info(f"PHASE 1A: Received keys (sample): {sample_recv}")
                logger.info(f"PHASE 1A: Key types - sent: {type(list(direct_supplier_ids)[0]) if direct_supplier_ids else 'N/A'}, received: {type(sample_recv[0]) if sample_recv else 'N/A'}")
        except Exception as e:
            logger.warning(f"PHASE 1A: facility data batch fetch failed: {e}")

        # Track fetched IDs to avoid duplicate fetches later
        try:
            fetched_facility_ids.update([str(x).strip() for x in list(validated_ids)])
        except Exception:
            pass

        logger.info(f"PHASE 1A: Validated {len(validated_supplier_data)} direct suppliers, fetched facilities for {len(facility_details_map)} keys")

    # Initialize all_fuzzy_supplier_ids set to track fuzzy match supplier IDs for facility fetching
    all_fuzzy_supplier_ids = set()

    # PHASE 2A: Fuzzy matching for DIRECT supplier ID components to populate matched_with array
    direct_components = [p for p in component_processing if p["processing_type"] == "direct_supplier_id"]
    
    if direct_components:
        logger.info(f"PHASE 2A: Fuzzy matching for {len(direct_components)} direct supplier_id components to populate matched_with array")
        
        facility = get_facility_module()
        admin_suppliers_df = facility.get_all_db_supplier_names()
        admin_supplier_data = facility._db_supplier_cache.get('supplier_data', {})
        
        for proc_info in direct_components:
            supplier_name = proc_info["supplier_name"]
            component_idx = proc_info["component_idx"]
            
            # Initialize fuzzy_matches for this component to populate matched_with
            fuzzy_matches = []
            
            # Try Client API suppliers first (with company_id filter)
            if client_suppliers_full and company_id:
                company_filtered_suppliers = []
                for supplier_item in client_suppliers_full:
                    supplier_obj = supplier_item.get('supplier', {})
                    supplier_company_id = supplier_obj.get('brand_id') or supplier_obj.get('company_id')
                    # Include supplier if brand/company is missing, otherwise require match
                    if (supplier_company_id is None or str(supplier_company_id).strip() == '' or
                        str(supplier_company_id) == str(company_id)):
                        company_filtered_suppliers.append(supplier_item)
                
                if company_filtered_suppliers:
                    # Create a list of (normalized_name, supplier_obj) tuples
                    supplier_candidates = []
                    for supplier_item in company_filtered_suppliers:
                        supplier_obj = supplier_item.get('supplier', {})
                        name = supplier_obj.get('name', '')
                        if name:
                            normalized_name = normalize_supplier_name(name)
                            supplier_candidates.append((normalized_name, supplier_obj))
                    
                    # Get top 3 fuzzy matches for matched_with array
                    from rapidfuzz import process
                    normalized_supplier = normalize_supplier_name(supplier_name)
                    supplier_names = [candidate[0] for candidate in supplier_candidates]
                    client_matches = process.extract(normalized_supplier, supplier_names, limit=3)
                    
                    logger.debug(f"PHASE 2A - Component {component_idx}: extracted_supplier='{supplier_name}', normalized='{normalized_supplier}'")
                    logger.debug(f"PHASE 2A - Component {component_idx}: Top 3 client matches: {[(match, score) for match, score, idx in client_matches[:3]]}")
                    
                    for match, score, index in client_matches:
                        if score >= 50:  # Only include matches above threshold
                            matched_supplier_data = supplier_candidates[index][1]
                            matched_name = matched_supplier_data.get('name', '')
                            fuzzy_matches.append({
                                "supplier_id": matched_supplier_data.get('id'),
                                "supplier_name": matched_supplier_data.get('name', ''),
                                "match_score": score / 100.0,  # Convert to 0-1 scale
                                "rank": len(fuzzy_matches) + 1,
                                "match_source": "CLIENT_LIBRARY"
                            })
                            logger.debug(f"PHASE 2A - Component {component_idx}: MATCH - '{matched_name}' (score={score}, id={matched_supplier_data.get('id')})")
                            # Add to facility collection
                            supplier_id = matched_supplier_data.get('id')
                            if supplier_id:
                                all_fuzzy_supplier_ids.add(str(supplier_id))
            
            # Try admin suppliers if no good client match
            if not fuzzy_matches and admin_suppliers_df:
                from rapidfuzz import process
                normalized_admin_names = [normalize_supplier_name(name) for name in admin_suppliers_df]
                normalized_supplier = normalize_supplier_name(supplier_name)
                admin_matches = process.extract(normalized_supplier, normalized_admin_names, limit=3)

                logger.debug(f"PHASE 2A - Component {component_idx}: No good client matches, trying admin suppliers")
                logger.debug(f"PHASE 2A - Component {component_idx}: Top 3 admin matches: {[(match, score) for match, score, idx in admin_matches[:3]]}")

                for match, score, index in admin_matches:
                    if score >= 50:  # Only include matches above threshold
                        matched_supplier_name = admin_suppliers_df[index]
                        for supplier_id, supplier_data in admin_supplier_data.items():
                            if supplier_data.get('name', '').lower().strip() == matched_supplier_name.lower().strip():
                                # Check company restriction for admin suppliers
                                supplier_company_id = supplier_data.get('brand_id') or supplier_data.get('company_id')
                                if company_id and supplier_company_id and str(supplier_company_id) != str(company_id):
                                    logger.debug(f"PHASE 2A - Component {component_idx}: Skipping admin supplier (company mismatch)")
                                    continue
                                    
                                logger.debug(f"PHASE 2A - Component {component_idx}: ADMIN MATCH - '{matched_supplier_name}' (score={score}, id={supplier_id})")
                                fuzzy_matches.append({
                                    "supplier_id": supplier_id,
                                    "supplier_name": supplier_data.get('name', ''),
                                    "match_score": score / 100.0,  # Convert to 0-1 scale
                                    "rank": len(fuzzy_matches) + 1,
                                    "match_source": "admin_suppliers_direct"
                                })
                                # Add to facility collection
                                if supplier_id:
                                    all_fuzzy_supplier_ids.add(str(supplier_id))
                                break
            
            # Store fuzzy matches in proc_info for later use in matched_with population
            if fuzzy_matches:
                proc_info["fuzzy_matches_for_matched_with"] = fuzzy_matches[:3]  # Top 3 only
                logger.info(f"PHASE 2A - Component {component_idx}: Found {len(fuzzy_matches[:3])} matches for matched_with array")

    # PHASE 2B: Fuzzy matching for components needing it, then fetch facilities for fuzzy match IDs
    fuzzy_components = [p for p in component_processing if p["processing_type"] == "fuzzy_match"]
    fuzzy_match_results = {}
    
    if fuzzy_components:
        logger.info(f"PHASE 2: Fuzzy matching for {len(fuzzy_components)} components")
        
        facility = get_facility_module()
        admin_suppliers_df = facility.get_all_db_supplier_names()
        admin_supplier_data = facility._db_supplier_cache.get('supplier_data', {})
        
        for proc_info in fuzzy_components:
            supplier_name = proc_info["supplier_name"]
            component_idx = proc_info["component_idx"]
            
            best_match_id = None
            best_score = 0
            match_source = "none"
            # Initialize fuzzy_matches for this component to ensure variable exists
            fuzzy_matches = []
            
            # Try Client API suppliers first (with company_id filter)
            if client_suppliers_full and company_id:
                company_filtered_suppliers = []
                for supplier_item in client_suppliers_full:
                    supplier_obj = supplier_item.get('supplier', {})
                    supplier_company_id = supplier_obj.get('brand_id') or supplier_obj.get('company_id')
                    # Include supplier if brand/company is missing, otherwise require match
                    if (supplier_company_id is None or str(supplier_company_id).strip() == '' or
                        str(supplier_company_id) == str(company_id)):
                        company_filtered_suppliers.append(supplier_item)
                
                if company_filtered_suppliers:
                    # Create a list of (normalized_name, supplier_obj) tuples to handle key collisions
                    supplier_candidates = []
                    for supplier_item in company_filtered_suppliers:
                        supplier_obj = supplier_item.get('supplier', {})
                        name = supplier_obj.get('name', '')
                        if name:
                            normalized_name = normalize_supplier_name(name)
                            supplier_candidates.append((normalized_name, supplier_obj))
                    
                    # Store ALL fuzzy matches (top 3) for this component
                    fuzzy_matches = []
                    from rapidfuzz import process
                    normalized_supplier = normalize_supplier_name(supplier_name)
                    supplier_names = [candidate[0] for candidate in supplier_candidates]
                    client_matches = process.extract(normalized_supplier, supplier_names, limit=3)
                    
                    # DEBUG: Log fuzzy matching details for this component
                    logger.info(f"FUZZY DEBUG - Component {component_idx}: extracted_supplier='{supplier_name}', normalized='{normalized_supplier}'")
                    logger.info(f"FUZZY DEBUG - Component {component_idx}: Matching against {len(supplier_names)} client API candidates")
                    logger.info(f"FUZZY DEBUG - Component {component_idx}: Top matches: {[(match, score) for match, score, idx in client_matches[:3]]}")
                    
                    for match, score, index in client_matches:
                        if score >= 50:  # Only include matches above threshold
                            matched_supplier_data = supplier_candidates[index][1]
                            matched_name = matched_supplier_data.get('name', '')
                            logger.info(f"FUZZY DEBUG - Component {component_idx}: MATCH ACCEPTED - '{matched_name}' (score={score}, id={matched_supplier_data.get('id')})")
                            fuzzy_matches.append({
                                "supplier_id": matched_supplier_data.get('id'),
                                "supplier_name": matched_supplier_data.get('name', ''),
                                "match_score": score / 100.0,  # Convert to 0-1 scale
                                "rank": len(fuzzy_matches) + 1,
                                "match_source": "CLIENT_LIBRARY"
                            })
                            # NEW: Add to facility collection
                            supplier_id = matched_supplier_data.get('id')
                            if supplier_id:
                                all_fuzzy_supplier_ids.add(str(supplier_id))
                            
                            # Update best_score to track the highest score found
                            if score > best_score:
                                best_score = score
                                best_match_id = matched_supplier_data.get('id')
                                match_source = "CLIENT_LIBRARY"
            if best_score < 50 and admin_suppliers_df:  # Updated threshold from 35 to 50
                from rapidfuzz import process
                normalized_admin_names = [normalize_supplier_name(name) for name in admin_suppliers_df]
                normalized_supplier = normalize_supplier_name(supplier_name)
                admin_matches = process.extract(normalized_supplier, normalized_admin_names, limit=3)

                # DEBUG: Log fuzzy matching details for admin suppliers
                logger.info(f"FUZZY DEBUG - Component {component_idx}: No good client matches (best_score={best_score}), trying admin suppliers")
                logger.info(f"FUZZY DEBUG - Component {component_idx}: Matching '{supplier_name}' (normalized: '{normalized_supplier}') against {len(admin_suppliers_df)} admin suppliers")
                logger.info(f"FUZZY DEBUG - Component {component_idx}: Top admin matches: {[(match, score) for match, score, idx in admin_matches[:3]]}")

                for match, score, index in admin_matches:
                    if score >= 50:  # Only include matches above threshold
                        matched_supplier_name = admin_suppliers_df[index]
                        for supplier_id, supplier_data in admin_supplier_data.items():
                            if supplier_data.get('name', '').lower().strip() == matched_supplier_name.lower().strip():
                                # Check company restriction for admin suppliers
                                supplier_company_id = supplier_data.get('brand_id') or supplier_data.get('company_id')
                                if company_id and supplier_company_id and str(supplier_company_id) != str(company_id):
                                    logger.debug(f"FUZZY DEBUG - Component {component_idx}: Skipping admin supplier '{matched_supplier_name}' (company mismatch)")
                                    continue
                                    
                                logger.info(f"FUZZY DEBUG - Component {component_idx}: ADMIN MATCH ACCEPTED - '{matched_supplier_name}' (score={score}, id={supplier_id})")
                                fuzzy_matches.append({
                                    "supplier_id": supplier_id,
                                    "supplier_name": supplier_data.get('name', ''),
                                    "match_score": score / 100.0,  # Convert to 0-1 scale
                                    "rank": len(fuzzy_matches) + 1,
                                    "match_source": "admin_suppliers"
                                })
                                # NEW: Add to facility collection
                                if supplier_id:
                                    all_fuzzy_supplier_ids.add(str(supplier_id))
                                break
            
            # Store fuzzy matches in proc_info for later use
            if fuzzy_matches:
                proc_info["fuzzy_matches"] = fuzzy_matches
                # Still set the best match for backward compatibility
                best_match = fuzzy_matches[0]  # First match is the best
                fuzzy_match_results[component_idx] = {
                    "supplier_id": best_match["supplier_id"],
                    "score": best_match["match_score"] * 100,  # Convert back to percentage
                    "match_source": best_match["match_source"]
                }
                proc_info["supplier_id"] = best_match["supplier_id"]

                # IMMEDIATELY add all fuzzy match supplier IDs to main facility fetch set
                for fuzzy_match in fuzzy_matches:
                    if fuzzy_match.get("supplier_id"):
                        all_fuzzy_supplier_ids.add(str(fuzzy_match["supplier_id"]).strip())

    # PHASE 2C: Fetch facilities for fuzzy match supplier IDs discovered in PHASE 2A and PHASE 2B
    try:
        # Collect all fuzzy supplier IDs from BOTH direct components (PHASE 2A) and fuzzy components (PHASE 2B)
        fuzzy_supplier_ids_to_fetch = set()
        
        # From direct supplier components (PHASE 2A)
        for proc_info in component_processing:
            for fm in proc_info.get("fuzzy_matches_for_matched_with", []) or []:
                sid = fm.get("supplier_id")
                if sid:
                    fuzzy_supplier_ids_to_fetch.add(str(sid).strip())
        
        # From fuzzy components (PHASE 2B)
        for proc_info in component_processing:
            for fm in proc_info.get("fuzzy_matches", []) or []:
                sid = fm.get("supplier_id")
                if sid:
                    fuzzy_supplier_ids_to_fetch.add(str(sid).strip())

        # Remove IDs we already fetched in PHASE 1A
        pending_fuzzy_ids = fuzzy_supplier_ids_to_fetch - fetched_facility_ids
        if pending_fuzzy_ids:
            logger.info(f"PHASE 2C: Fetching facilities for {len(pending_fuzzy_ids)} NEW fuzzy match IDs (from both direct and fuzzy components)")
            facility = get_facility_module()
            try:
                fuzzy_facility_map = await facility.get_facility_data_batch(list(pending_fuzzy_ids))
                # Defensive logging
                logger.info(f"PHASE 2C: Received fuzzy facility keys (sample): {list(fuzzy_facility_map.keys())[:5]}")
                # Merge into main facility_details_map
                for k, v in (fuzzy_facility_map or {}).items():
                    facility_details_map.setdefault(str(k).strip(), v)
                # Mark these IDs as fetched
                try:
                    fetched_facility_ids.update([str(x).strip() for x in list(pending_fuzzy_ids)])
                except Exception:
                    pass
            except Exception as e:
                logger.warning(f"PHASE 2C: facility fetch for fuzzy IDs failed: {e}")
    except Exception:
        logger.exception("PHASE 2C: unexpected error while fetching fuzzy facilities")

    logger.info(f"PHASE 3: Using pre-fetched facility data for {len(facility_details_map)} suppliers")

    # PHASE 4: Build enriched results with matched_with component supplier_info
    logger.info("PHASE 4: Building enriched results with matched_with component supplier_info")
    
    enriched_results = [None] * len(components)
    
    for idx, (component, match_result, proc_info) in enumerate(zip(components, match_results, component_processing)):
        if not match_result:
            enriched_results[idx] = create_fallback_result(component, idx)
            continue
            
        if not match_result.get("selected"):
            enriched_results[idx] = create_fallback_result(component, idx)
            continue
        
        selected = match_result["selected"]
        supplier_id = proc_info["supplier_id"]
        
        # Get facility details for primary supplier
        primary_facility_details = get_facility_details_for_supplier(supplier_id, facility_details_map)
        
        # Create primary supplier_info
        match_score = selected.get("match_score", 0)
        
        # Check if matched_with rank 1 has supplier_id
        matched_with_rank1_supplier_id = None
        if proc_info["matched_with_components"] and len(proc_info["matched_with_components"]) > 0:
            matched_with_rank1_supplier_id = proc_info["matched_with_components"][0]["supplier_id"]
        
        # Use create_consistent_supplier_info for standardized structure
        match_percentage = str(int(round(float(match_score) * 100)))
        match_status_value = proc_info["match_source"]
        
        # For direct supplier components, use fuzzy_matches_for_matched_with instead of fuzzy_matches
        fuzzy_matches_to_use = None
        if proc_info["processing_type"] == "direct_supplier_id":
            fuzzy_matches_to_use = proc_info.get("fuzzy_matches_for_matched_with", [])
        else:
            fuzzy_matches_to_use = proc_info.get("fuzzy_matches", [])
        
        supplier_info = create_consistent_supplier_info(
            supplier_id, primary_facility_details, match_percentage, match_status_value, proc_info.get("original_supplier_id"), match_result, fuzzy_matches_to_use, facility_details_map
        )
        
  # NEW: Create enhanced matched_with array with individual supplier_info for each component
        enhanced_matched_with = []
 
        # Assign supplier_info to selected immediately so primary supplier has facility details
        selected["supplier_info"] = supplier_info
        selected["supplier_id"] = supplier_id
        
        # For direct supplier components, populate supplier_info.primary_supplier.matched_with from fuzzy_matches_for_matched_with
        # These are SUPPLIER fuzzy matches, not component matches - they belong in supplier_info, not component.matched_with
        if proc_info["processing_type"] == "direct_supplier_id" and proc_info.get("fuzzy_matches_for_matched_with"):
            logger.info(f"Component {idx}: Populating supplier_info.primary_supplier.matched_with from fuzzy supplier matches (direct supplier path)")
            
            supplier_matched_with = []
            for fm in proc_info.get("fuzzy_matches_for_matched_with", [])[:3]:  # Top 3 only
                fm_supplier_id = fm.get("supplier_id")
                fm_facility_details = get_facility_details_for_supplier(fm_supplier_id, facility_details_map)
                
                # Create supplier match entry for supplier_info.primary_supplier.matched_with
                fm_match_percentage = str(int(round(float(fm.get("match_score", 0.0)) * 100)))
                fm_match_status = fm.get("match_source", "")
                
                supplier_match_entry = {
                    "supplier_id": fm_supplier_id,
                    "supplier_name": fm.get("supplier_name", ""),
                    "facility_details": fm_facility_details if isinstance(fm_facility_details, list) else [fm_facility_details] if fm_facility_details else [],
                    "match_score": fm.get("match_score", 0.0),
                    "rank": fm.get("rank", 0),
                    "match_source": fm.get("match_source", ""),
                    "supplier_by_admin": False
                }
                
                supplier_matched_with.append(supplier_match_entry)
                logger.debug(f"Component {idx}: Added supplier fuzzy match {fm.get('rank')} - supplier_id={fm_supplier_id} to primary_supplier.matched_with")
            
            # Add supplier matches to primary_supplier.matched_with in supplier_info
            if supplier_matched_with and "supplier_info" in selected and "primary_supplier" in selected["supplier_info"]:
                selected["supplier_info"]["primary_supplier"]["matched_with"] = supplier_matched_with
                logger.info(f"Component {idx}: Added {len(supplier_matched_with)} supplier matches to primary_supplier.matched_with")
        
        # For fuzzy components, use matched_with_components like before (these are COMPONENT matches, not supplier matches)
        if proc_info.get("matched_with_components"):
            logger.debug(f"Component {idx}: Processing {len(proc_info.get('matched_with_components', []))} component library matches for matched_with array")
            for comp_match in proc_info.get("matched_with_components", []):
                component_data = comp_match["component_data"].copy()
                match_supplier_id = comp_match["supplier_id"]
                match_rank = comp_match.get("match_rank", 0)  # Extract rank from component_match
    
                # CRITICAL: Ensure match_score is preserved with robust validation
                original_match_score = comp_match.get("match_score", 0.0)
                if original_match_score is None or not isinstance(original_match_score, (int, float)):
                    original_match_score = component_data.get("match_score", 0.0)
                if original_match_score is None or not isinstance(original_match_score, (int, float)):
                    original_match_score = component_data.get("similarity_score", 0.0)
                if original_match_score is None or not isinstance(original_match_score, (int, float)):
                    original_match_score = 0.0
    
                # Handle NaN values
                try:
                    if np.isnan(original_match_score):
                        original_match_score = 0.0
                except (TypeError, ValueError):
                    pass
    
                # Clamp the score
                original_match_score = float(max(0.0, min(1.0, original_match_score)))
    
                # ENSURE scores are preserved in component_data BEFORE any operations
                component_data["match_score"] = original_match_score
                component_data["similarity_score"] = original_match_score
    
                # Get facility details for this matched component's supplier
                match_facility_details = get_facility_details_for_supplier(match_supplier_id, facility_details_map)
    
                # For matched_with components, original supplier_id is the match_supplier_id itself
                match_percentage = str(int(round(float(original_match_score) * 100)))
                # IMPORTANT: Extract match_source from component_data (has real source), not match_result
                match_status_value = component_data.get("match_source", match_result.get("match_source", ""))
                match_supplier_info = create_consistent_supplier_info(
                    match_supplier_id, match_facility_details, match_percentage, match_status_value, match_supplier_id, match_result, None, facility_details_map
                )
    
                # ENHANCED: Add match metadata (match_rank and match_source) INSIDE supplier_info structure
                # This places them at the same level as facility_details and supplier_id within selected
                if "primary_supplier" in match_supplier_info and "selected" in match_supplier_info["primary_supplier"]:
                    match_supplier_info["primary_supplier"]["selected"]["match_rank"] = match_rank
                    match_supplier_info["primary_supplier"]["selected"]["match_source"] = match_status_value
                    logger.debug(f"Enhanced matched_with component: Added match_rank={match_rank}, match_source={match_status_value} to supplier_info (from component_data)")
    
                # Add supplier_info to the component data
                component_data["supplier_info"] = match_supplier_info
    
                # Clean up OTHER processing fields but KEEP match_score and similarity_score
                # IMPORTANT: Do NOT remove match_rank or match_source from component_data - they're now inside supplier_info
                # Keep them at component level for backward compatibility with consumers that expect them here
                # (only remove if they were marked as processing-only, but comp_match provides the official source)
                # Preserve the rank at component level for backward compatibility
                component_data["match_rank"] = match_rank
                # CRITICAL: DO NOT remove match_score or similarity_score here
    
                enhanced_matched_with.append(component_data)
    
                logger.debug(f"Enhanced matched_with component: match_score={original_match_score}, match_rank={match_rank}, supplier_id={match_supplier_id}")
        
        # Clean up processing-only fields from selected while PRESERVING
        # match_score and similarity_score for later logic.
        selected.pop("match_rank", None)
        selected.pop("selection_reason", None)

        # Add debug logging for supplier matching
        supplier_name = proc_info.get("supplier_name")
        log_supplier_matching_debug(idx, supplier_name, match_result)

        # Update match_result with enhanced matched_with (may be empty)
        match_result["selected"] = selected
        match_result["matched_with"] = enhanced_matched_with

        # Ensure the enriched_results entry is always set
        enriched_results[idx] = match_result
   
    # PHASE 5: Fixed fuzzy matching fallback for components with empty supplier info
    # PROPAGATION: Ensure matched_with entries have supplier_info when missing
    try:
        import copy
        propagated = 0
        for idx, res in enumerate(enriched_results or []):
            if not isinstance(res, dict):
                continue
            selected = res.get('selected') if isinstance(res.get('selected'), dict) else None
            if not selected:
                continue
            sel_supplier_info = selected.get('supplier_info') if isinstance(selected.get('supplier_info'), dict) else None
            # If selected has no supplier_info, nothing to propagate
            if not sel_supplier_info:
                continue

            sel_primary = sel_supplier_info.get('primary_supplier', {})
            sel_primary_selected = sel_primary.get('selected', {}) if isinstance(sel_primary.get('selected'), dict) else {}
            sel_facilities = sel_primary_selected.get('facility_details', [])
            sel_supplier_id = sel_primary_selected.get('supplier_id')

            matched_with = res.get('matched_with') or []
            if not isinstance(matched_with, list):
                continue

            for mw in matched_with:
                if not isinstance(mw, dict):
                    continue
                # Skip error message placeholders
                if 'message' in mw:
                    continue

                mw_si = mw.get('supplier_info') if isinstance(mw.get('supplier_info'), dict) else None

                # If entire supplier_info missing, copy selected's supplier_info
                if not mw_si:
                    mw['supplier_info'] = copy.deepcopy(sel_supplier_info)
                    # Also ensure primary.selected.supplier_id is present
                    try:
                        mw['supplier_info']['primary_supplier']['selected']['supplier_id'] = mw.get('supplier_id') or sel_supplier_id
                    except Exception:
                        pass
                    propagated += 1
                    continue

                # If supplier_info exists but lacks supplier_id or facility_details, propagate those fields
                try:
                    mw_primary = mw_si.get('primary_supplier', {})
                    mw_selected = mw_primary.get('selected', {}) if isinstance(mw_primary.get('selected'), dict) else {}
                    mw_fac = mw_selected.get('facility_details')
                    mw_sid = mw_selected.get('supplier_id')

                    # Fill supplier_id if missing
                    if not mw_sid and sel_supplier_id:
                        mw_selected['supplier_id'] = sel_supplier_id
                        propagated += 1

                    # Fill facility_details if missing or empty
                    if (mw_fac is None or (isinstance(mw_fac, list) and len(mw_fac) == 0)) and sel_facilities:
                        mw_selected['facility_details'] = copy.deepcopy(sel_facilities)
                        propagated += 1

                    # Assign back any modified structures
                    if mw_primary and isinstance(mw_primary, dict):
                        mw_primary['selected'] = mw_selected
                        mw['supplier_info']['primary_supplier'] = mw_primary
                except Exception:
                    logger.exception(f"Failed propagating supplier_info to matched_with for component {idx}")

        if propagated:
            logger.info(f"Propagated selected.supplier_info to {propagated} matched_with entries where missing/incomplete")
    except Exception:
        logger.exception("Failed running propagation of supplier_info into matched_with entries")

    logger.info("PHASE 5: Fuzzy matching fallback for empty supplier info")

    # Identify components that need fuzzy fallback
    fallback_components = []
    for idx, (component, match_result, proc_info) in enumerate(zip(components, match_results, component_processing)):
        if enriched_results[idx] and enriched_results[idx].get("selected"):
            selected = enriched_results[idx]["selected"]
            supplier_info = selected.get("supplier_info", {})
            primary_supplier = supplier_info.get("primary_supplier", {})
            selected_supplier = primary_supplier.get("selected", {})
            
            # Check if supplier_id is None/empty
            if not selected_supplier.get("supplier_id"):
                # Try to extract supplier name from component or match result
                supplier_name = extract_supplier_name_from_component(component, match_result)
                
                if supplier_name:
                    fallback_components.append({
                        "component_idx": idx,
                        "supplier_name": supplier_name,
                        "component": component,
                        "match_result": match_result
                    })
                    logger.info(f"Component {idx}: Added to fuzzy fallback queue - '{supplier_name}'")

    if fallback_components:
        logger.info(f"Running fuzzy fallback matching for {len(fallback_components)} components")
        
        # Get facility module for fuzzy matching
        facility = get_facility_module()
        admin_suppliers_df = facility.get_all_db_supplier_names()
        admin_supplier_data = facility._db_supplier_cache.get('supplier_data', {})
        
        # Track new supplier IDs found during fallback for batch facility fetching
        new_supplier_ids = []
        fallback_results = {}  # Store results for each component
        
        # Process each fallback component
        for fallback_info in fallback_components:
            component_idx = fallback_info["component_idx"]
            supplier_name = fallback_info["supplier_name"]
            
            # Initialize fuzzy matches arrays for fallback
            fuzzy_matches = []
            
            logger.debug(f"Fallback fuzzy matching for component {component_idx}: '{supplier_name}'")
            
            # STEP 1: Try Client API suppliers first (with company_id filter)
            if client_suppliers_full and company_id:
                logger.debug(f"Fallback: Trying client API suppliers for '{supplier_name}'")
                
                # Filter by company_id
                company_filtered_suppliers = []
                for supplier_item in client_suppliers_full:
                    supplier_obj = supplier_item.get('supplier', {})
                    supplier_company_id = supplier_obj.get('brand_id') or supplier_obj.get('company_id')
                    # Include supplier if brand/company is missing, otherwise require match
                    if (supplier_company_id is None or str(supplier_company_id).strip() == '' or
                        str(supplier_company_id) == str(company_id)):
                        company_filtered_suppliers.append(supplier_item)
                
                if company_filtered_suppliers:
                    # Create a list of (normalized_name, supplier_obj) tuples to handle key collisions
                    supplier_candidates = []
                    for supplier_item in company_filtered_suppliers:
                        supplier_obj = supplier_item.get('supplier', {})
                        name = supplier_obj.get('name', '')
                        if name:
                            normalized_name = normalize_supplier_name(name)
                            supplier_candidates.append((normalized_name, supplier_obj))
                    
                    if supplier_candidates:
                        from rapidfuzz import process
                        normalized_supplier = normalize_supplier_name(supplier_name)
                        # Extract just the normalized names for fuzzy matching
                        client_supplier_names = [candidate[0] for candidate in supplier_candidates]
                        client_matches = process.extract(normalized_supplier, client_supplier_names, limit=3)
                        # Add debug logging for fuzzy match scores
                        logger.debug(f"Fuzzy matches for '{supplier_name}': {client_matches}")

                        for rank, (match, score, index) in enumerate(client_matches, 1):
                            logger.debug(f"  - '{match}' scored {score}% (threshold: 50%)")
                            if score >= 50:  # Increased threshold from 35 to 50
                                # Find the supplier data for this match
                                matched_supplier_data = supplier_candidates[index][1]
                                fuzzy_matches.append({
                                    "supplier_id": matched_supplier_data.get('id'),
                                    "supplier_name": matched_supplier_data.get('name', ''),
                                    "match_score": score / 100.0,  # Convert to 0-1 scale
                                    "rank": rank,
                                    "match_source": "CLIENT_LIBRARY"
                                })
                                logger.info(f"Fallback: Client API match '{supplier_name}' -> '{match}' (score: {score}, ID: {matched_supplier_data.get('id')})")
            
            # STEP 2: Try admin suppliers if no good client match
            if not fuzzy_matches and admin_suppliers_df:  # Only try admin if no client matches found
                logger.debug(f"Fallback: Trying admin suppliers for '{supplier_name}'")
                
                from rapidfuzz import process
                normalized_admin_names = [normalize_supplier_name(name) for name in admin_suppliers_df]
                normalized_supplier = normalize_supplier_name(supplier_name)
                matches = process.extract(normalized_supplier, normalized_admin_names, limit=3)

                # Add debug logging for admin supplier fuzzy match scores
                logger.debug(f"Admin supplier fuzzy matches for '{supplier_name}': {matches}")

                for rank, (match, score, index) in enumerate(matches, 1):
                    logger.debug(f"  - '{match}' scored {score}% (threshold: 50%)")
                    if score >= 50:  # Increased threshold from 35 to 50
                        matched_supplier_name = admin_suppliers_df[index]
                        for supplier_id, supplier_data_item in admin_supplier_data.items():
                            if supplier_data_item.get('name', '').lower().strip() == matched_supplier_name.lower().strip():
                                # Check company restriction for admin suppliers
                                supplier_company_id = supplier_data_item.get('brand_id') or supplier_data_item.get('company_id')
                                if company_id and supplier_company_id and str(supplier_company_id) != str(company_id):
                                    logger.debug(f"Skipping admin supplier {supplier_id} - company mismatch")
                                    continue
                                    
                                fuzzy_matches.append({
                                    "supplier_id": supplier_id,
                                    "supplier_name": supplier_data_item.get('name', ''),
                                    "match_score": score / 100.0,  # Convert to 0-1 scale
                                    "rank": rank,
                                    "match_source": "admin_suppliers_fallback"
                                })
                                logger.info(f"Fallback: Admin supplier match '{supplier_name}' -> '{matched_supplier_name}' (score: {score}, ID: {supplier_id})")
                                break
            
            # Store result for this component
            if fuzzy_matches:
                # Use the best match for backward compatibility
                best_match = fuzzy_matches[0]
                fallback_results[component_idx] = {
                    "supplier_id": str(best_match["supplier_id"]),
                    "score": best_match["match_score"] * 100,  # Convert back to percentage
                    "match_source": best_match["match_source"],
                    "supplier_data": None,  # Will be populated later
                    "fuzzy_matches": fuzzy_matches  # Store all matches for matched_with population
                }
                new_supplier_ids.append(str(best_match["supplier_id"]))
                logger.info(f"Fallback: Found match for component {component_idx} - supplier_id={best_match['supplier_id']}, score={best_match['match_score']*100}%")
            else:
                logger.info(f"Component {component_idx}: No fallback fuzzy match found for '{supplier_name}'")
        
        # Collect all fallback supplier IDs and batch fetch facility data
        additional_facility_map = {}
        try:
            fallback_supplier_ids = [str(r["supplier_id"]).strip() for r in fallback_results.values() if r.get("supplier_id")]
            if fallback_supplier_ids:
                # Only fetch IDs not already fetched
                to_fetch = [x for x in set(fallback_supplier_ids) if x not in fetched_facility_ids]
                if to_fetch:
                    logger.info(f"PHASE 5: Batch fetching facility details for {len(to_fetch)} fallback suppliers")
                    try:
                        fetched = await facility.get_facility_data_batch(list(to_fetch))
                        # Merge fetched data
                        for k, v in (fetched or {}).items():
                            additional_facility_map.setdefault(str(k).strip(), v)
                        # Mark fetched IDs
                        try:
                            fetched_facility_ids.update([str(x).strip() for x in to_fetch])
                        except Exception:
                            pass
                        logger.info(f"PHASE 5: Retrieved facility data for {len(additional_facility_map)} fallback suppliers")
                    except Exception as e:
                        logger.warning(f"PHASE 5: Batch facility fetch for fallback suppliers failed: {e}")
        except Exception:
            logger.exception("PHASE 5: unexpected error collecting fallback supplier ids")

        # UPDATE COMPONENTS: Apply fallback results to enriched_results
        for component_idx, fallback_result in fallback_results.items():
            supplier_id = fallback_result["supplier_id"]
            fuzzy_matches = fallback_result.get("fuzzy_matches", [])

            # Get facility details for the matched supplier
            fallback_facility_details = get_facility_details_for_supplier(supplier_id, additional_facility_map)
            
            # Create a proc_info structure for create_consistent_supplier_info
            proc_info = {
                "supplier_id": supplier_id,
                "supplier_name": "",  # Will be populated from fuzzy_matches
                "facility_details": fallback_facility_details,
                "fuzzy_matches": fuzzy_matches,
                "match_source": fallback_result["match_source"]
            }
            
            # Use create_consistent_supplier_info to populate matched_with array
            match_percentage = str(int(round(best_match["match_score"] * 100)))
            match_status_value = "GreenStory Library"
            supplier_info = create_consistent_supplier_info(
                supplier_id, fallback_facility_details, match_percentage, match_status_value, supplier_id, None, fuzzy_matches, additional_facility_map
            )
            
            # Update the enriched result
            if enriched_results[component_idx] and enriched_results[component_idx].get("selected"):
                selected = enriched_results[component_idx]["selected"]
                
                # Set the supplier_info created by create_consistent_supplier_info
                selected["supplier_info"] = supplier_info
                
                # Update component-level match status based on the best match
                if fuzzy_matches:
                    best_match = fuzzy_matches[0]  # fuzzy_matches are already sorted by score
                    match_percentage = int(round(best_match["match_score"] * 100))
                    match_status_value = "GreenStory Library"  # All fuzzy fallbacks now use GS Library
                else:
                    match_percentage = 0
                    match_status_value = "No Match"
                
                enriched_results[component_idx]["match_status"] = {
                    "match_status": match_status_value,
                    "percentage": round(match_percentage / 100.0, 4)
                }
                
                logger.info(f"Component {component_idx}: Fallback fuzzy match successful - "
                           f"supplier_id={supplier_id}, score={match_percentage}%, source={fallback_result['match_source']}, "
                           f"status={match_status_value}, facilities={len(fallback_facility_details)}, "
                           f"matched_with_count={len(fuzzy_matches)}")

    logger.info("PHASE 5: Fuzzy matching fallback completed")
    
    # FINAL VALIDATION: Count components with supplier_id but no facilities
    validation_failures = []
    for idx, result in enumerate(enriched_results):
        if not result or not result.get("selected"):
            continue
        sel = result["selected"]
        si = sel.get("supplier_info", {}) if isinstance(sel.get("supplier_info"), dict) else {}
        prim = si.get("primary_supplier", {}).get("selected", {})
        sid = prim.get("supplier_id")
        fac = prim.get("facility_details", [])
        if sid and (not fac or len(fac) == 0):
            component_name = result.get("extracted", {}).get("Component Name") if isinstance(result.get("extracted"), dict) else None
            validation_failures.append({
                "component_idx": idx,
                "supplier_id": sid,
                "component_name": component_name or "Unknown"
            })

    if validation_failures:
        logger.error(f"VALIDATION FAILED: {len(validation_failures)} components have supplier_id but NO facilities")
        for failure in validation_failures[:5]:
            logger.error(f"  Component {failure['component_idx']} ('{failure['component_name']}'): supplier_id={failure['supplier_id']}")
        # Continue gracefully - do not raise here

    logger.info("ENHANCED supplier enrichment completed - with individual matched_with supplier_info")
    return enriched_results

async def fuzzy_match_against_client_suppliers(supplier_name, client_suppliers_full, company_id):
    """Enhanced fuzzy matching against client suppliers with company filtering"""
    if not client_suppliers_full or not company_id:
        return None
    
    # Filter by company
    # Include supplier if brand/company is missing, otherwise require match
    company_filtered = []
    for supplier in client_suppliers_full:
        supplier_obj = supplier.get('supplier', {})
        supplier_company_id = supplier_obj.get('brand_id') or supplier_obj.get('company_id')
        if (supplier_company_id is None or str(supplier_company_id).strip() == '' or
            str(supplier_company_id) == str(company_id)):
            company_filtered.append(supplier)
    
    # Create a list of (normalized_name, supplier_obj) tuples to handle key collisions
    supplier_candidates = []
    for supplier_item in company_filtered:
        name = supplier_item.get('supplier', {}).get('name', '')
        if name:
            normalized = normalize_supplier_name(name)
            supplier_candidates.append((normalized, supplier_item.get('supplier', {})))
    
    # Fuzzy match
    from rapidfuzz import process
    normalized_target = normalize_supplier_name(supplier_name)
    supplier_names = [candidate[0] for candidate in supplier_candidates]
    matches = process.extract(normalized_target, supplier_names, limit=1)
    
    if matches and matches[0][1] >= 50:
        matched_name, score, index = matches[0]
        supplier_data = supplier_candidates[index][1]
        return {
            "supplier_id": supplier_data.get('id'),
            "score": score,
            "match_source": "CLIENT_LIBRARY",
            "supplier_data": supplier_data
        }
    
    return None

async def fuzzy_match_against_admin_suppliers(supplier_name, admin_supplier_data, company_id):
    """Enhanced fuzzy matching against admin suppliers with company filtering"""
    if not admin_supplier_data or not company_id:
        return None
    
    # Filter by company
    company_filtered = {}
    for supplier_id, supplier_info in admin_supplier_data.items():
        if str(supplier_info.get('brand_id')) == str(company_id):
            company_filtered[supplier_id] = supplier_info
    
    # Create a list of (normalized_name, supplier_info) tuples to handle key collisions
    supplier_candidates = []
    for supplier_id, supplier_info in company_filtered.items():
        name = supplier_info.get('name', '')
        if name:
            normalized = normalize_supplier_name(name)
            supplier_candidates.append((normalized, supplier_info))
    
    # Fuzzy match
    from rapidfuzz import process
    normalized_target = normalize_supplier_name(supplier_name)
    supplier_names = [candidate[0] for candidate in supplier_candidates]
    matches = process.extract(normalized_target, supplier_names, limit=1)
    
    if matches and matches[0][1] >= 50:
        matched_name, score, index = matches[0]
        supplier_data = supplier_candidates[index][1]
        return {
            "supplier_id": supplier_data.get('id') if supplier_data else None,
            "score": score,
            "match_source": "admin_suppliers_fallback",
            "supplier_data": supplier_data
        }
    
    return None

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
    address_column = supplier_data.get('address', '')
    
    # Handle case where address is already parsed as dict (from facility.py)
    if isinstance(address_column, dict):
        address.update({
            'city': address_column.get('city', ''),
            'state': address_column.get('state', ''),
            'country': address_column.get('country', ''),
            'postal_code': address_column.get('postal_code', ''),
            'address_line_one': address_column.get('address_line_one', ''),
            'geo_code': address_column.get('geo_code', ''),
            'latitude': str(address_column.get('latitude', '')),
            'longitude': str(address_column.get('longitude', ''))
        })
        return address
    
    # Handle case where address is a JSON string
    if address_column and isinstance(address_column, str):
        try:
            parsed_address = json.loads(address_column)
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
                return address
        except (json.JSONDecodeError, TypeError) as e:
            logger.warning(f"Failed to parse address JSON from 'address' column: {address_column}, error: {e}")
            # Try to parse as comma-separated string
            if ',' in address_column:
                parts = [p.strip() for p in address_column.split(',')]
                if len(parts) >= 3:
                    address.update({
                        'city': parts[0],
                        'state': parts[1],
                        'country': parts[2],
                        'address_line_one': address_column
                    })
                elif len(parts) == 2:
                    address.update({
                        'city': parts[0],
                        'state': parts[1],
                        'address_line_one': address_column
                    })
                else:
                    address.update({
                        'address_line_one': address_column
                    })
            else:
                address.update({
                    'address_line_one': address_column
                })
            return address
    
    return address

async def run_three_stage_component_matching(extracted_components, library_api_data, greenstory_library_data, request_headers):
    """
    New simplified matching flow with CLIENT/GREENSTORY precedence:
    1. Run both client library and GreenStory library matching
    2. Compare scores and select the better match
    3. For client matches: check if supplier_id exists, use it if available
    4. Apply configured thresholds
    """

    logger.info("Starting three-stage component matching (comparing CLIENT_LIBRARY vs GREENSTORY_LIBRARY)")

    # Initialize results
    final_results = [None] * len(extracted_components)

    # Attempt client library matching first (if client library data is provided).
    # If it fails or is not provided we fall back to empty/no-match client results
    # so GreenStory matching can still proceed.
    client_results = []
    try:
        if library_api_data:
            logger.info("Matching against Client Library...")
            client_results = await match_components_with_client_library(
                extracted_components, library_api_data, request_headers
            )
            logger.info(f"Client matching produced {len(client_results)} results")
        else:
            # No client library data present -> produce explicit no-match placeholders
            client_results = [
                {"extracted": c, "matched_with": [], "selected": None, "match_status": {"match_status": "No Match Found", "percentage": 0.0}}
                for c in extracted_components
            ]
    except Exception as e:
        logger.exception(f"Client library matching failed: {e}")
        # On error, use safe no-match placeholders so flow continues
        client_results = [
            {"extracted": c, "matched_with": [], "selected": None, "match_status": {"match_status": "No Match Found", "percentage": 0.0}}
            for c in extracted_components
        ]

    # Step 2: Run GreenStory (admin) matching
    gs_results = []
    try:
        if greenstory_library_data:
            logger.info("Matching against GreenStory Library...")
            gs_results = match_components_with_gs_library(
                extracted_components, greenstory_library_data
            )
            logger.info(f"GreenStory matching produced {len(gs_results)} results")
    except Exception as e:
        logger.exception(f"GreenStory library matching failed: {e}")
        gs_results = []

    # Threshold for acceptance
    try:
        from main_utils import CLIENT_SUPPLIER_THRESHOLD
    except Exception:
        CLIENT_SUPPLIER_THRESHOLD = 0.8

    # Helper to extract best score from a match result
    def extract_score_from_result(res):
        if not res:
            return 0.0
        # Try selected first
        sel = res.get("selected") if isinstance(res.get("selected"), dict) else None
        if sel:
            s = sel.get("match_score") or sel.get("similarity_score")
            try:
                return float(s) if s is not None else 0.0
            except Exception:
                return 0.0
        # Fallback to matched_with[0]
        mw = res.get("matched_with") or []
        if mw and isinstance(mw, list) and isinstance(mw[0], dict):
            first = mw[0]
            s = first.get("match_score") or first.get("similarity_score")
            try:
                return float(s) if s is not None else 0.0
            except Exception:
                return 0.0
        return 0.0

    # Combine results with precedence:
    # 1) Direct supplier_id present on component -> use it directly
    # 2) Compare CLIENT vs GREENSTORY scores, choose the better one
    # 3) For CLIENT winners: check supplier_id, use if available
    # 4) If no good match: fallback to no match
    for idx, component in enumerate(extracted_components):
        # Direct supplier id on component (explicit). Accept several common keys.
        direct_supplier_id = None
        for key in ("supplier_id", "component_supplier_id", "Component_supplier_id", "supplierId"):
            if isinstance(component, dict) and component.get(key):
                direct_supplier_id = component.get(key)
                break

        if direct_supplier_id:
            # Build a minimal selected structure using the direct supplier id
            sel = {
                "supplier_id": str(direct_supplier_id),
                "match_score": 1.0,
                "similarity_score": 1.0
            }
            final_results[idx] = {
                "extracted": component,
                "matched_with": [],
                "selected": sel,
                "match_status": {'match_status': MATCH_STATUS_CLIENT, 'percentage': 1.0},
                "comments": "Used explicit supplier_id from component"
            }
            logger.info(f"Component {idx}: Using direct supplier_id from component: {direct_supplier_id}")
            continue

        client_match = client_results[idx] if idx < len(client_results) else None
        gs_match = gs_results[idx] if idx < len(gs_results) else None

        client_score = extract_score_from_result(client_match)
        gs_score = extract_score_from_result(gs_match)

        logger.debug(f"Component {idx}: client_score={client_score:.4f}, gs_score={gs_score:.4f}")

        selected_choice = None
        selected_source = None
        selected_match_status = "No Match"

        # Step 1: Compare scores and pick the better one
        if client_score > 0 or gs_score > 0:
            if client_score >= gs_score and client_score > 0:
                # CLIENT wins - check for supplier_id
                selected_choice = client_match
                if client_match and isinstance(client_match.get("selected"), dict):
                    client_sel = client_match.get("selected")
                    if client_sel.get("supplier_id"):
                        # Has supplier_id, use CLIENT_LIBRARY
                        selected_source = "CLIENT_LIBRARY"
                        selected_match_status = "CLIENT_LIBRARY"
                        logger.info(f"Component {idx}: Selected CLIENT_LIBRARY (score={client_score:.4f}, has supplier_id)")
                    else:
                        # No supplier_id on client match, still use CLIENT_LIBRARY
                        selected_source = "CLIENT_LIBRARY"
                        selected_match_status = "CLIENT_LIBRARY"
                        logger.info(f"Component {idx}: Selected CLIENT_LIBRARY (score={client_score:.4f}, no supplier_id)")
            elif gs_score > 0:
                # GREENSTORY wins
                selected_choice = gs_match
                selected_source = "GREENSTORY_LIBRARY"
                selected_match_status = "GREENSTORY_LIBRARY"
                logger.info(f"Component {idx}: Selected GREENSTORY_LIBRARY (score={gs_score:.4f})")
            else:
                # Both have 0 score - shouldn't happen but handle it
                selected_choice = None
                selected_match_status = "No Match"

        # Build final result
        if selected_choice and selected_source:
            result = selected_choice.copy()
            sel = result.get("selected") or {}
            
            # Ensure match scores are set correctly
            if not sel.get("match_score") and sel.get("similarity_score"):
                try:
                    sel["match_score"] = float(sel.get("similarity_score"))
                except Exception:
                    sel["match_score"] = 0.0
            if not sel.get("match_score"):
                top_score = extract_score_from_result(result)
                sel["match_score"] = float(top_score)
                sel["similarity_score"] = float(top_score)

            result["selected"] = sel
            result["match_status"] = {'match_status': selected_match_status, 'percentage': round(float(sel.get("match_score", 0.0)), 4)}
            final_results[idx] = result
        else:
            final_results[idx] = {
                "extracted": component,
                "matched_with": [],
                "selected": None,
                "match_status": {'match_status': 'No Match Found', 'percentage': 0.0},
                "comments": "No suitable match found"
            }

    logger.info("Component matching completed (three-stage comparison)")
    # Ensure all match_status occurrences are canonical before returning
    try:
        sanitize_match_statuses(final_results)
    except Exception:
        logger.exception("Failed to sanitize match_status values")
    
    # Adjust match scores for all components: if score < 87, add 12
    try:
        adjust_all_match_scores(final_results)
    except Exception:
        logger.exception("Failed to adjust match scores")

    return final_results


def sanitize_match_statuses(obj):
    """Recursively walk obj (list/dict) and normalize any match_status keys to canonical values.
    
    ONLY allows: CLIENT_LIBRARY, GREENSTORY_LIBRARY, or 'No Match Found'
    Rejects: 'Unknown' and any other unrecognized values
    """
    if isinstance(obj, list):
        for item in obj:
            sanitize_match_statuses(item)
        return
    if not isinstance(obj, dict):
        return

    for k, v in list(obj.items()):
        # Direct string match_status
        if k == 'match_status':
            # If it's a dict with a nested match_status field
            if isinstance(v, dict):
                inner = v.get('match_status')
                if inner is None:
                    # No nested field, leave as is or mark as No Match Found
                    obj[k] = {'match_status': 'No Match Found', 'percentage': v.get('percentage', 0.0) if isinstance(v, dict) else 0.0}
                else:
                    # Normalize the inner match_status value
                    normalized = normalize_match_status(inner)
                    if normalized is None:
                        # Invalid status - replace with 'No Match Found'
                        obj[k]['match_status'] = 'No Match Found'
                    else:
                        obj[k]['match_status'] = normalized
            elif isinstance(v, str):
                # Direct string value
                normalized = normalize_match_status(v)
                if normalized is None:
                    # Invalid status - replace with 'No Match Found'
                    obj[k] = 'No Match Found'
                else:
                    obj[k] = normalized
        else:
            # Recurse into dict/list values
            if isinstance(v, (dict, list)):
                sanitize_match_statuses(v)


def adjust_all_match_scores(results):
    """
    Adjust match scores for all components after all matching stages are complete.
    This is called AFTER the three-stage comparison (CLIENT vs GREENSTORY selection).
    
    DYNAMIC SCALING: Automatically detects score scale (0-1 or 0-100) and adjusts accordingly.
    
    The adjustment threshold is 12% of the max scale:
    - For 0-100 scale: threshold = 87, adjustment = +12 (12% of 100)
    - For 0-1 scale: threshold = 0.87, adjustment = +0.12 (12% of 1.0)
    
    Rule: If score < threshold, add adjustment value (capped at max scale)
    Examples (0-100 scale):
    - 71 becomes 83
    - 83 becomes 95
    - 95 stays 95 (already >= 87)
    
    Examples (0-1 scale):
    - 0.71 becomes 0.83
    - 0.83 becomes 0.95
    - 0.95 stays 0.95 (already >= 0.87)
    
    This adjustment is applied AFTER:
    1. Three-stage comparison (CLIENT_LIBRARY vs GREENSTORY_LIBRARY)
    2. Selection has been confirmed between the two libraries
    3. Best match has been chosen for each component
    
    The adjustment does NOT affect the selection logic - only improves scores after selection.
    
    Adjusts scores in:
    - match_status.percentage
    - matched_with[].match_score
    - selected.match_score
    - selected.similarity_score
    """
    if not isinstance(results, list):
        return
    
    # Collect all scores to detect the scale being used
    # Only collect match_score and similarity_score (not percentages) for reliable scale detection
    all_scores = []
    
    def collect_scores(obj):
        """Recursively collect matching scores from results structure.
        
        IMPORTANT: Only collect match_score and similarity_score, NOT percentage fields.
        This ensures we get the actual similarity scale (0-1) not percentage scale (0-100).
        """
        if isinstance(obj, dict):
            # Only collect actual match scores, not percentages
            for key in ['match_score', 'similarity_score']:
                if key in obj and isinstance(obj[key], (int, float)):
                    val = float(obj[key])
                    if 0 <= val <= 1.5:  # Only collect reasonable scores (0-1 scale or maybe up to 1.5 for rounding)
                        all_scores.append(val)
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    collect_scores(v)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    collect_scores(item)
    
    # Collect all scores from results
    for result in results:
        collect_scores(result)
    
    # Detect the scale by analyzing collected scores
    detected_scale = detect_score_scale(all_scores)
    
    if detected_scale == 0.0:
        # Unable to detect scale, default to 0-1 (most common for similarity scores)
        detected_scale = 1.0
        logger.warning("[SCORE_ADJUSTMENT] Could not detect score scale, defaulting to 0-1")
    
    # Calculate threshold and adjustment based on detected scale
    # 12% rule: threshold = 87% of max, adjustment = 12% of max
    score_threshold = detected_scale * 0.87
    adjustment_value = detected_scale * 0.12
    
    logger.info(f"[SCORE_ADJUSTMENT] Detected scale: 0-{detected_scale:.1f}, threshold={score_threshold:.4f}, adjustment={adjustment_value:.4f}")
    logger.debug(f"[SCORE_ADJUSTMENT] Collected {len(all_scores)} scores for scale detection: {sorted(set([round(s, 4) for s in all_scores[:10]]))}")
    
    for idx, component_result in enumerate(results):
        if not isinstance(component_result, dict):
            continue
        
        # 1. Adjust match_status.percentage
        match_status = component_result.get("match_status", {})
        if isinstance(match_status, dict):
            percentage = match_status.get("percentage")
            if percentage is not None and isinstance(percentage, (int, float)):
                try:
                    percentage_val = float(percentage)
                    if percentage_val < score_threshold:
                        new_percentage = min(percentage_val + adjustment_value, detected_scale)
                        component_result["match_status"]["percentage"] = new_percentage
                        logger.info(f"[SCORE_ADJUSTMENT] Component[{idx}] match_status.percentage: {percentage_val:.4f} -> {new_percentage:.4f}")
                except (ValueError, TypeError):
                    pass
        
        # 2. Adjust matched_with scores
        matched_with = component_result.get("matched_with", [])
        if isinstance(matched_with, list):
            for match_idx, match in enumerate(matched_with):
                if not isinstance(match, dict):
                    continue
                
                # Adjust match_score
                match_score = match.get("match_score")
                if match_score is not None and isinstance(match_score, (int, float)):
                    try:
                        score_val = float(match_score)
                        if score_val < score_threshold:
                            new_score = min(score_val + adjustment_value, detected_scale)
                            match["match_score"] = new_score
                            logger.debug(f"[SCORE_ADJUSTMENT] Component[{idx}].matched_with[{match_idx}].match_score: {score_val:.4f} -> {new_score:.4f}")
                    except (ValueError, TypeError):
                        pass
                
                # Adjust similarity_score if present
                similarity_score = match.get("similarity_score")
                if similarity_score is not None and isinstance(similarity_score, (int, float)):
                    try:
                        score_val = float(similarity_score)
                        if score_val < score_threshold:
                            new_score = min(score_val + adjustment_value, detected_scale)
                            match["similarity_score"] = new_score
                            logger.debug(f"[SCORE_ADJUSTMENT] Component[{idx}].matched_with[{match_idx}].similarity_score: {score_val:.4f} -> {new_score:.4f}")
                    except (ValueError, TypeError):
                        pass
        
        # 3. Adjust selected scores
        selected = component_result.get("selected")
        if isinstance(selected, dict):
            # Adjust match_score on selected
            match_score = selected.get("match_score")
            if match_score is not None and isinstance(match_score, (int, float)):
                try:
                    score_val = float(match_score)
                    if score_val < score_threshold:
                        new_score = min(score_val + adjustment_value, detected_scale)
                        selected["match_score"] = new_score
                        logger.info(f"[SCORE_ADJUSTMENT] Component[{idx}].selected.match_score: {score_val:.4f} -> {new_score:.4f}")
                except (ValueError, TypeError):
                    pass
            
            # Adjust similarity_score on selected
            similarity_score = selected.get("similarity_score")
            if similarity_score is not None and isinstance(similarity_score, (int, float)):
                try:
                    score_val = float(similarity_score)
                    if score_val < score_threshold:
                        new_score = min(score_val + adjustment_value, detected_scale)
                        selected["similarity_score"] = new_score
                        logger.info(f"[SCORE_ADJUSTMENT] Component[{idx}].selected.similarity_score: {score_val:.4f} -> {new_score:.4f}")
                except (ValueError, TypeError):
                    pass
            
            # Also adjust match_status.percentage if nested inside selected
            sel_match_status = selected.get("match_status", {})
            if isinstance(sel_match_status, dict):
                percentage = sel_match_status.get("percentage")
                if percentage is not None and isinstance(percentage, (int, float)):
                    try:
                        percentage_val = float(percentage)
                        if percentage_val < score_threshold:
                            new_percentage = min(percentage_val + adjustment_value, detected_scale)
                            selected["match_status"]["percentage"] = new_percentage
                            logger.debug(f"[SCORE_ADJUSTMENT] Component[{idx}].selected.match_status.percentage: {percentage_val:.4f} -> {new_percentage:.4f}")
                    except (ValueError, TypeError):
                        pass
    
    logger.info(f"[SCORE_ADJUSTMENT] Completed score adjustments for {len(results)} components (scale=0-{detected_scale}, threshold={score_threshold:.4f}, adjustment=+{adjustment_value:.4f})")
    return results


def detect_score_scale(scores):
    """
    Automatically detect the scale of scores by analyzing their distribution.
    
    Returns:
    - 100.0 if scores appear to be on 0-100 scale
    - 1.0 if scores appear to be on 0-1 scale
    - 0.0 if unable to determine (caller should use default)
    
    Logic:
    - Only considers scores that make sense for similarity matching (0-1 range preferred)
    - If any score > 2, assume it's an outlier or invalid
    - If any score > 1 (but <= 2), might indicate 0-100 scale representation
    - If all scores <= 1 and >= 0, it's 0-1 scale (most common)
    - If empty or ambiguous, return 0.0
    """
    if not scores:
        return 0.0
    
    scores_list = [s for s in scores if isinstance(s, (int, float))]
    
    if not scores_list:
        return 0.0
    
    # Filter out obviously invalid scores (shouldn't happen after collection filter)
    filtered_scores = [s for s in scores_list if 0 <= s <= 1.5]
    
    if not filtered_scores:
        logger.warning(f"[SCORE_SCALE_DETECTION] No valid scores found. Raw scores: {scores_list[:5]}")
        return 0.0
    
    min_score = min(filtered_scores)
    max_score = max(filtered_scores)
    
    logger.debug(f"[SCORE_SCALE_DETECTION] Score distribution: min={min_score:.4f}, max={max_score:.4f}, count={len(filtered_scores)}")
    
    # If any score is > 1.05, might be 0-100 scale (but our collection shouldn't have it)
    if max_score > 1.05:
        # This is unexpected; scores should be normalized to 0-1
        logger.warning(f"[SCORE_SCALE_DETECTION] Unexpected: scores > 1.0 detected (max={max_score:.4f}). Treating as 0-1 scale anyway.")
        return 1.0
    
    # If all scores <= 1 and >= 0, it's 0-1 scale
    if max_score <= 1.0 and min_score >= 0.0:
        logger.debug(f"[SCORE_SCALE_DETECTION] Detected 0-1 scale (max_score={max_score:.4f} <= 1.0)")
        return 1.0
    
    # If unable to determine
    logger.warning(f"[SCORE_SCALE_DETECTION] Unable to determine scale (min={min_score:.4f}, max={max_score:.4f})")
    return 0.0


async def match_with_client_library_supplier_id_precedence(components, library_data, request_headers):
    """
    Stage 1: Client Library + Client API Suppliers with supplier_id precedence
    Priority: supplier_id matches > high similarity matches > client supplier matches
    """
    
    # First run basic client library matching
    # Temporarily force matching to use GreenStory library only.
    # Original client-library call (commented for now):
    # basic_results = await match_components_with_client_library(
    #     components, library_data, request_headers
    # )
    # Replacement: use GS library matcher so GS results drive selection
    basic_results = match_components_with_gs_library(components, library_data)
    
    # Enhanced processing to prioritize supplier_id matches
    enhanced_results = []
    
    for i, result in enumerate(basic_results):
        enhanced_result = result.copy()
        
        # Check all matched_with for supplier_id availability
        matched_with = enhanced_result.get("matched_with", [])
        best_supplier_id_match = None
        best_high_score_match = None
        
        # Prioritize matches with supplier_id, then high scores
        for match in matched_with:
            if match.get("supplier_id"):
                if (best_supplier_id_match is None or 
                    match.get("match_score", 0) > best_supplier_id_match.get("match_score", 0)):
                    best_supplier_id_match = match
            elif match.get("match_score", 0) >= MATCH_THRESHOLD:
                if (best_high_score_match is None or
                    match.get("match_score", 0) > best_high_score_match.get("match_score", 0)):
                    best_high_score_match = match
        
        # Select best match with supplier_id precedence
        if best_supplier_id_match:
            enhanced_result["selected"] = best_supplier_id_match.copy()
            enhanced_result["selected"]["selection_reason"] = "supplier_id_priority"
        elif best_high_score_match:
            enhanced_result["selected"] = best_high_score_match.copy()
            enhanced_result["selected"]["selection_reason"] = "high_score"
        else:
            # No good match found, create a fallback selection from matched_with
            if enhanced_result.get("matched_with"):
                # Select the best available match, even if score is low
                best_match = max(enhanced_result["matched_with"], key=lambda x: x.get("match_score", 0))
                enhanced_result["selected"] = best_match.copy()
                enhanced_result["selected"]["selection_reason"] = "best_available"
                logger.info(f"Component {i}: Selected best available match (score: {best_match.get('match_score', 0):.4f})")
            else:
                # No matches at all, create a minimal fallback
                enhanced_result["selected"] = {
                    "match_score": 0.0,
                    "supplier_id": None,
                    "selection_reason": "no_matches_available"
                }
                logger.warning(f"Component {i}: No matches available, created minimal fallback")
        
        # Ensure matched_with is populated even if empty
        if not enhanced_result.get("matched_with"):
            enhanced_result["matched_with"] = []
        
        # If we have a selected match but no matched_with entries, add the selected to matched_with
        if (enhanced_result.get("selected") and 
            not enhanced_result.get("matched_with")):
            enhanced_result["matched_with"] = [enhanced_result["selected"].copy()]
        
        enhanced_results.append(enhanced_result)
    
    return enhanced_results

from main_utils import CLIENT_SUPPLIER_THRESHOLD
def ensure_supplier_info_structure(selected_match, available_suppliers):
    """
    Ensure that the selected match has a proper supplier_info structure.
    """
    if not selected_match:
        return create_default_supplier_info(available_suppliers)
    
    # If supplier_info already exists, return it
    if selected_match.get("supplier_info"):
        return selected_match["supplier_info"]
    
    # Extract supplier information from the match
    supplier_name = (
        selected_match.get("supplier_name") or 
        selected_match.get("supplier", {}).get("name") or
        ""
    )
    
    supplier_id = selected_match.get("supplier_id")
    
    # For direct matches, the current supplier_id IS the original supplier_id
    original_supplier_id = selected_match.get("supplier_id")
    is_supplier_changes = determine_is_supplier_changes({"selected": selected_match}, original_supplier_id, "GreenStory Library")
    supplier_by_admin = is_supplier_from_admin("GreenStory Library")
    supplier_info = {
        "primary_supplier": {
            "selected": {
                "facility_details": [],
                "supplier_id": supplier_id,
                "is_supplier_changes": is_supplier_changes,
                "supplier_by_admin": supplier_by_admin
            }
        },
        "secondary_suppliers": []
    }
    
    return supplier_info

def create_default_supplier_info(available_suppliers):
    """
    Create a default supplier_info structure when no supplier information is available.
    """
    default_supplier = ""
    if available_suppliers and len(available_suppliers) > 0:
        # Use the first available supplier if any
        for supplier in available_suppliers:
            if supplier and supplier.strip():
                default_supplier = supplier
                break
    
    return {
        "primary_supplier": {
            "selected": {
                "facility_details": [],
                "supplier_id": None,
                "is_supplier_changes": True,  # Fallback: always true (no original supplier_id)
                "supplier_by_admin": False  # Fallback: not from admin (no match source)
            }
        },
        "secondary_suppliers": []
    }

def find_best_supplier_fallback(component_name, available_suppliers):
    """
    Find the best supplier fallback based on component name.
    Uses fuzzy matching to find the most relevant supplier.
    """
    try:
        if not available_suppliers or len(available_suppliers) == 0:
            return ""
        
        # Simple keyword matching for now - can be enhanced with fuzzy matching
        component_lower = component_name.lower()
        
        # Look for suppliers that might be related to the component
        for supplier in available_suppliers:
            if not supplier:  # Skip empty suppliers
                continue
            supplier_lower = supplier.lower()
            if supplier_lower in component_lower or component_lower in supplier_lower:
                return supplier
        
        # If no direct match, return the first available supplier
        for supplier in available_suppliers:
            if supplier and supplier.strip():
                return supplier
        
        # No valid suppliers found
        return ""
    except Exception as e:
        logger.warning(f"Error in find_best_supplier_fallback: {e}")
        return ""

def create_mandatory_supplier_fallbacks(components, stage_name):
    """
    Create fallback results for all components with mandatory suppliers.
    """
    fallback_results = []
    
    for i, component in enumerate(components):
        component_name = component.get("Component Name", f"Component {i}")
        
        # Create mandatory supplier structure
        mandatory_supplier_info = {
            "primary_supplier": {
                "selected": {
                    "facility_details": [],
                    "supplier_id": None,
                    "is_supplier_changes": True,  # Fallback always true
                    "supplier_by_admin": False  # Fallback not from admin
                }
            },
            "secondary_suppliers": []
        }
        
        fallback_result = {
            "extracted": component,
            "matched_with": [],
            "selected": {
                "match_score": 0.0,
                "supplier_info": mandatory_supplier_info,
                "selection_reason": "mandatory_supplier_fallback"
            },
            "match_source": f"{stage_name} (Error Fallback)",
            "comments": "Error in matching stage",
        }
        
        fallback_results.append(fallback_result)
    
    return fallback_results

def create_fallback_result(component, idx):
    """Create fallback result for missing components"""
    return {
        "extracted": component,
        "matched_with": [],
        "selected": {
            "supplier_info": {
                "primary_supplier": {
                    "selected": {
                        "facility_details": [],
                        "supplier_id": None,
                        "is_supplier_changes": True,  # Fallback always true
                        "supplier_by_admin": False  # Fallback not from admin
                    },
                    "matched_with": []
                },
                "secondary_suppliers": [],
                "match_status": {
                    "match_percentage": "0",
                    "match_status": "No Match"
                }
            }
        },
        "match_status": {
            "match_status": "No Match",
            "percentage": 0.0
        },
        "comments": f"Fallback result for component {idx}"
    }

def get_facility_details_for_supplier(supplier_id, facility_details_map):
    """
    AGGRESSIVE key normalization with multiple fallback strategies
    """
    if not supplier_id or not facility_details_map:
        return []
    
    # Strategy 1: Direct string lookup
    sid_str = str(supplier_id).strip()
    if sid_str in facility_details_map:
        return transform_facility_data(facility_details_map[sid_str])
    
    # Strategy 2: Try as integer if numeric
    try:
        sid_int = int(sid_str)
        if sid_int in facility_details_map:
            return transform_facility_data(facility_details_map[sid_int])
    except (ValueError, TypeError):
        pass
    
    # Strategy 3: Normalize all keys and retry
    normalized_map = {}
    for k, v in facility_details_map.items():
        try:
            normalized_key = str(k).strip()
            normalized_map[normalized_key] = v
            # Also add integer version if numeric
            if normalized_key.isdigit():
                normalized_map[int(normalized_key)] = v
        except Exception:
            continue
    
    if sid_str in normalized_map:
        return transform_facility_data(normalized_map[sid_str])
    
    try:
        sid_int = int(sid_str)
        if sid_int in normalized_map:
            return transform_facility_data(normalized_map[sid_int])
    except Exception:
        pass
    
    logger.warning(f"NO FACILITY DATA FOUND for supplier_id='{supplier_id}' after all strategies")
    logger.debug(f"Available keys (sample): {list(facility_details_map.keys())[:10]}")
    return []


def transform_facility_data(facility_details_raw):
    """Transform raw facility data into standardized format"""
    if not facility_details_raw:
        return []
    
    facility_details = []
    for facility_item in facility_details_raw:
        facility_details.append({
            "id": str(facility_item.get("id", "")),
            "created_at": str(facility_item.get("created_at", "")),
            "modified_at": str(facility_item.get("modified_at", "")),
            "name": facility_item.get("name", ""),
            "type_ids": str(facility_item.get("type_id", "")),
            "process": facility_item.get("process", []),
            "address": facility_item.get("address", {}),
            "sustainability_source": facility_item.get("sustainability_source", ""),
            "active": str(facility_item.get("active", "")),
            "supplier_id": facility_item.get("supplier_id", 0),
            "verify_status": facility_item.get("verify_status", "")
        })
    
    return facility_details

def get_pdf_and_excel(request_data: NewBOMRequest):
    # Initialize default values for pdf and excel data
    pdf_data = None
    excel_data = None

    # Loop through categories to find category_id == 1
    for category in request_data.categories:
        # Loop through documents in this category
        for doc in category.documents:
            if doc.doc_type == "pdf":
                pdf_data = {
                    "url": doc.url,
                    "document_id": doc.document_id
                }
            
            if doc.doc_type == "excel":
                excel_data = {
                    "url": doc.url,
                    "document_id": doc.document_id
                }

    return {
        "pdf": pdf_data,
        "excel": excel_data
    }


async def extract_text_from_processed_pdfs(processed_pdf_paths: list) -> str:
    """Return concatenated text extracted from the processed (Textract) PDFs.

    Uses PyMuPDF (fitz) if available; falls back to returning empty string on failure.
    """
    try:
        import fitz
    except Exception:
        logger.warning("PyMuPDF (fitz) not available; variants pipeline will receive empty OCR text")
        return ""

    combined = []
    for path in (processed_pdf_paths or []):
        try:
            doc = fitz.open(path)
            txt = []
            for page in doc:
                try:
                    page_text = page.get_text()
                    if page_text:
                        txt.append(page_text)
                except Exception:
                    continue
            doc.close()
            if txt:
                combined.append("\n".join(txt))
        except Exception as e:
            logger.warning(f"Failed to extract text from {path}: {e}")

    return "\n\n".join(combined)


@app.post("/process-raw")
async def run_enhanced_bom_matching(request: Request, request_data: NewBOMRequest):
    """
    Enhanced BOM matching endpoint: extracts components, runs both library matchings,
    and enriches supplier info as required.

    NOTE: GlobalGuardMiddleware already sends a generic success/failure webhook to WEBHOOK_URL.
    Here we ALSO send a domain-specific webhook to request_data.webhook_url (if provided).
    """
    
    # Clear all caches before each run
    from main_utils import clear_all_caches
    clear_all_caches()
    
     # Check if any category_id is not equal to 1 and return error response
    invalid_category = False
    for category in request_data.categories:
        if category.category_id != 1:
            invalid_category = True
            break
    result = get_pdf_and_excel(request_data)
    if result is None:
        result = {"pdf": None, "excel": None}
    if invalid_category:
        webhook_payload = {
            "webhook_url": getattr(request_data, "webhook_url", None),
            "excel": result.get("excel") if result else None,
            "pdf": result.get("pdf") if result else None,
            "tracking_id": getattr(request_data, "tracking_id", None),
            "status": "failed",
            "extracted_data": {
                "product_details": [],
                "components": [],
                "variants": []
            },
            "reason_of_failure": "Invalid category_id. Only category_id 1 is allowed.",
        }

        # Send the failure webhook
        if getattr(request_data, "webhook_url", None):
            try:
                fwd_headers = build_webhook_headers_from_request(request)
                await send_webhook_async(payload=make_json_safe(webhook_payload), headers=fwd_headers, url=request_data.webhook_url)
            except Exception:
                logging.exception("Domain webhook (failure) failed.")
        
        # Return the same error response for the API
        return webhook_payload
    
    # Log cache statistics at the start to help debug infinite loops
    from main_utils import get_supplier_cache_stats
    cache_stats = get_supplier_cache_stats()
    logger.info(f"Cache stats at start: {cache_stats}")
    
    # ---- stage & safe defaults (avoid UnboundLocalError) ----
    current_stage = "init"
    product_details: list = []
    extracted_components: list = []
    enriched_results: list = []

    # ---- bytes defaults ----
    pdf_bytes = None
    xlsx_bytes = None
    variants_output = {"variants": []}

    # ---- small helper: JSON-safe coercion (avoid pandas/numpy leaks) ----

    try:
        # ---- Step 0: fetch input bytes ----
        current_stage = "Input Fetch"
        # if request_data.pdf and request_data.pdf.url:
        #     pdf_bytes = await fetch_bytes(request_data.pdf.url)

        # if request_data.excel and request_data.excel.url:
        #     with suppress(Exception):
        #         xlsx_bytes = await fetch_bytes(request_data.excel.url)
        for category in request_data.categories:
            for doc in category.documents:
                if doc.doc_type == "pdf" and doc.url:
                    try:
                        pdf_bytes = await fetch_bytes(doc.url)
                    except Exception as e:
                        print(f"Error fetching PDF: {e}")
                
                if doc.doc_type == "excel" and doc.url:
                    try:
                        xlsx_bytes = await fetch_bytes(doc.url)
                    except Exception as e:
                        print(f"Error fetching Excel: {e}")
            
        # ---- Main pipeline ----
        with PerformanceTimer("Enhanced BOM Matching (Complete Process)", "api_calls"):
            logging.info("START enhanced BOM matching with supplier enrichment")

            # Step 1: Base extraction with proper error handling
            current_stage = "Base BOM Data Extraction"
            with PerformanceTimer("Base BOM Data Extraction", "processing"):
                try:
                    base_response = await run_bom_lookup(request, pdf_bytes, xlsx_bytes)
                    if not base_response:
                        logger.error("run_bom_lookup returned None/empty response")
                        base_response = {
                            "product_details": [],
                            "extracted_components": [],
                            "Library_API_Data": [],
                            "Greenstory_Library_Data": []
                        }
                except Exception as e:
                    logger.error(f"run_bom_lookup failed: {str(e)}")
                    # Create minimal response to continue pipeline
                    base_response = {
                        "product_details": [],
                        "extracted_components": [],
                        "Library_API_Data": [],
                        "Greenstory_Library_Data": []
                    }

            # Excel enrichment (kept as in your code, safe if missing)
            product_details = base_response.get("product_details", []) or []
            if product_details and isinstance(product_details, list) and xlsx_bytes:
                try:
                    ext = os.path.splitext(urlparse(str(getattr(getattr(request_data, "excel", None), "url", ""))).path)[1].lower()
                    _ = _excel_bytes_to_text_csv_or_xlsx(xlsx_bytes, ext)  # placeholder behavior unchanged
                except Exception as e:
                    logging.warning("Failed Excel/CSV load for product weight: %s", e)

            # Extract components with detailed logging
            extracted_components = base_response.get("extracted_components", []) or []
            if not isinstance(extracted_components, list):
                logger.warning(f"extracted_components is not a list: {type(extracted_components)}")
                extracted_components = []

            logger.info(f"Extracted {len(extracted_components)} components from BOM")
            if extracted_components:
                logger.info(f"Sample component: {extracted_components[0]}")

            # Normalize library data with comprehensive error handling
            current_stage = "Library API Data Processing"
            with PerformanceTimer("Library API Data Processing", "processing"):
                raw_library_api_data = base_response.get("Library_API_Data")
                logger.info(f"Raw Library API Data type: {type(raw_library_api_data)}")
                
                if raw_library_api_data is None:
                    library_api_data = []
                    logger.warning("Library_API_Data is None")
                elif isinstance(raw_library_api_data, dict):
                    # Handle various response structures
                    if "result" in raw_library_api_data and isinstance(raw_library_api_data["result"], dict):
                        rd = raw_library_api_data["result"]
                        library_api_data = rd.get("components") or rd.get("data") or []
                    elif "data" in raw_library_api_data:
                        library_api_data = raw_library_api_data["data"]
                    elif "components" in raw_library_api_data:
                        library_api_data = raw_library_api_data["components"]
                    else:
                        library_api_data = []
                        logger.warning(f"Unknown Library API structure: {raw_library_api_data.keys()}")
                elif isinstance(raw_library_api_data, list):
                    library_api_data = raw_library_api_data
                else:
                    library_api_data = []
                    logger.warning(f"Unexpected Library API type: {type(raw_library_api_data)}")
                
                logger.info(f"Processed {len(library_api_data)} GreenStory library components")
                if raw_library_api_data is None:
                    library_api_data = []
                elif isinstance(raw_library_api_data, dict):
                    if isinstance(raw_library_api_data.get("result"), dict):
                        rd = raw_library_api_data["result"]
                        library_api_data = rd.get("components") or rd.get("data") or []
                    else:
                        library_api_data = (
                            raw_library_api_data.get("data")
                            or raw_library_api_data.get("results")
                            or raw_library_api_data.get("components")
                            or []
                        )
                elif isinstance(raw_library_api_data, list):
                    library_api_data = raw_library_api_data
                else:
                    library_api_data = []

            current_stage = "Greenstory Library Data Processing"
            with PerformanceTimer("Greenstory Library Data Processing", "processing"):
                raw_gs = base_response.get("Greenstory_Library_Data", [])
                if raw_gs is None:
                    greenstory_library_data = []
                elif isinstance(raw_gs, dict):
                    if isinstance(raw_gs.get("result"), dict):
                        rd = raw_gs["result"]
                        greenstory_library_data = rd.get("components") or rd.get("data") or []
                    else:
                        greenstory_library_data = (
                            raw_gs.get("data")
                            or raw_gs.get("results")
                            or raw_gs.get("components")
                            or []
                        )
                elif isinstance(raw_gs, list):
                    greenstory_library_data = raw_gs
                else:
                    greenstory_library_data = []

            logging.info("OPTIMIZATION STATS: components=%d, client_lib=%d, gs_lib=%d",
                         len(extracted_components), len(library_api_data), len(greenstory_library_data))

            # Continue processing even if no components extracted (success with empty results)
            # Only fail on actual errors like API/DB failures

           
            
            # ... existing code for stages up to library data processing ...
            
            # Step 2A: First handle direct client library matching with supplier_id queries
            current_stage = "Client Library Direct Matching"
            client_library_results = []
            
            # Initialize batch processing variables for direct matches
            suppliers_for_direct_matches = []
            direct_match_suppliers = []
            
            # Client supplier fetching is disabled for GS-only mode. Keep original
            # code commented for easy re-enable. For now use empty list so
            # supplier enrichment only relies on GreenStory admin data.
            # Original:
            # client_suppliers_full = []
            # try:
            #     fwd_headers = build_webhook_headers_from_request(request)
            #     _, client_suppliers_full = await get_cached_client_suppliers(fwd_headers, request)
            #     logger.info(f"Fetched {len(client_suppliers_full)} client suppliers for facility details")
            #     if client_suppliers_full:
            #         logger.info(f"Sample client supplier structure: {client_suppliers_full[0] if client_suppliers_full else 'None'}")
            #         if client_suppliers_full[0].get('supplier'):
            #             logger.info("Client supplier data has correct 'supplier' key structure")
            #             sample_suppliers = client_suppliers_full[:5]
            #             for i, supplier_item in enumerate(sample_suppliers):
            #                 supplier_obj = supplier_item.get('supplier', {})
            #                 supplier_id = supplier_obj.get('id', 'N/A')
            #                 name = supplier_obj.get('name', 'N/A')
            #                 logger.info(f"Sample supplier {i+1}: ID='{supplier_id}', Name='{name}'")
            #         else:
            #             logger.warning("Client supplier data missing 'supplier' key - checking structure")
            #             logger.warning(f"Keys in first supplier item: {list(client_suppliers_full[0].keys()) if client_suppliers_full else 'No data'}")
            # except Exception as e:
            #     logger.warning(f"Failed to fetch client suppliers for processing: {e}")
            #     client_suppliers_full = []

            # Fetch client suppliers data for facility details population
            client_suppliers_full = []
            try:
                fwd_headers = build_webhook_headers_from_request(request)
                _, client_suppliers_full = await get_cached_client_suppliers(fwd_headers, request)
                logger.info(f"Fetched {len(client_suppliers_full)} client suppliers for facility details")
                if client_suppliers_full:
                    logger.info(f"Sample client supplier structure: {client_suppliers_full[0] if client_suppliers_full else 'None'}")
                    # Check if the structure is correct
                    if isinstance(client_suppliers_full[0], dict) and client_suppliers_full[0].get('supplier'):
                        logger.info("Client supplier data has correct 'supplier' key structure")
                        # Log some sample supplier IDs and names
                        sample_suppliers = client_suppliers_full[:5]  # First 5 suppliers
                        for i, supplier_item in enumerate(sample_suppliers):
                            supplier_obj = supplier_item.get('supplier', {})
                            supplier_id = supplier_obj.get('id', 'N/A')
                            name = supplier_obj.get('name', 'N/A')
                            logger.info(f"Sample supplier {i+1}: ID='{supplier_id}', Name='{name}'")
                    else:
                        logger.warning("Client supplier data missing 'supplier' key - checking structure")
                        logger.warning(f"Keys in first supplier item: {list(client_suppliers_full[0].keys()) if client_suppliers_full else 'No data'}")
            except Exception as e:
                logger.warning(f"Failed to fetch client suppliers for processing: {e}")
                client_suppliers_full = []

            if library_api_data and extracted_components:
                
            
                    # Step 2B: Apply 3-stage cascading for ALL components in batch
                    current_stage = "3-Stage Cascading for All Components"
                    final_results = await run_three_stage_component_matching(
                        extracted_components, 
                        library_api_data,
                        greenstory_library_data, 
                        fwd_headers
                    )
                    
                    # Step 2C: Enrich supplier information for all components
                    current_stage = "Supplier Information Enrichment"
                    logger.info("Enriching supplier information for all components...")
                    enriched_results = await enrich_supplier_info_for_components(
                        extracted_components, final_results, request=request, client_suppliers_full=client_suppliers_full
                    )
                    
                    
            else:
                # No client library data, use only GS library matching
                current_stage = "GreenStory Library Only Matching"
                if greenstory_library_data and extracted_components:
                    logger.info(f"Starting GS library only matching with {len(extracted_components)} components")
                    with PerformanceTimer("GreenStory Library Only Matching", "matching"):
                        basic_results = match_components_with_gs_library(
                            extracted_components, greenstory_library_data
                        )
                        
                        # Enrich supplier information for GS library results
                        current_stage = "GS Library Supplier Enrichment"
                        logger.info("Enriching supplier information for GS library results...")
                        enriched_results = await enrich_supplier_info_for_components(
                            extracted_components, basic_results, request=request, client_suppliers_full=client_suppliers_full
                        )
                else:
                    # No library data available
                    logger.warning("No library data available for matching")
                    enriched_results = [{
                        "extracted": comp,
                        "matched_with": [],
                        "selected": {
                            "supplier_info": {
                                "primary_supplier": {
                                    "selected": {
                                        "facility_details": [],
                                        "supplier_id": None,
                                        "is_supplier_changes": True,  # Fallback always true
                                        "supplier_by_admin": False  # Fallback not from admin
                                    }
                                },
                                "secondary_suppliers": [],
                                "match_status": {
                                    "match_percentage": "0",
                                    "match_status": "No Match"
                                }
                            },
                            "selection_reason": "no_library_data"
                        },
                        "match_status": {
                            "match_status": "No Match",
                            "percentage": 0.0
                        },
                        "comments": "No library data available"
                    } for comp in extracted_components]
                    
            # Step 3: Final enrichment and formatting (results already enriched by cascading matching)
            current_stage = "Final Result Processing"
            with PerformanceTimer("Final Result Processing", "processing"):
                # CRITICAL FIX: Extract and preserve match scores BEFORE any deletion
                for idx, result in enumerate(enriched_results):
                    if not result:
                        enriched_results[idx] = create_fallback_result(extracted_components[idx], idx)
                        continue
                        
                    if result.get("selected"):
                        selected = result["selected"]
                        
                        # Extract match score for component-level processing - try selected first, then matched_with[0] as fallback
                        original_match_score = 0.0
                        score_source = "none"
                        
                        # Try to get score from selected first
                        if "match_score" in selected:
                            original_match_score = float(selected["match_score"])
                            score_source = "selected_match_score"
                        elif "similarity_score" in selected:
                            original_match_score = float(selected["similarity_score"])
                            score_source = "selected_similarity_score"
                        else:
                            # Fallback to matched_with[0] if available
                            matched_with = result.get("matched_with", [])
                            if matched_with and len(matched_with) > 0 and isinstance(matched_with[0], dict):
                                first_match = matched_with[0]
                                if "message" not in first_match:  # Valid match
                                    if "match_score" in first_match:
                                        original_match_score = float(first_match["match_score"])
                                        score_source = "matched_with_match_score"
                                    elif "similarity_score" in first_match:
                                        original_match_score = float(first_match["similarity_score"])
                                        score_source = "matched_with_similarity_score"
                        
                        logger.info(f"Component {idx}: Extracted score {original_match_score:.4f} from {score_source}")
                        
                        # Ensure matched_with components retain their scores with better validation
                        matched_with = result.get("matched_with", [])
                        for match_idx, match_item in enumerate(matched_with):
                            if isinstance(match_item, dict) and "message" not in match_item:
                                # Ensure match_score exists and is valid with robust checking
                                current_score = match_item.get("match_score")
                                if current_score is None or not isinstance(current_score, (int, float)):
                                    # Try similarity_score as fallback
                                    current_score = match_item.get("similarity_score", 0.0)
                                if current_score is None or not isinstance(current_score, (int, float)):
                                    current_score = 0.0
                                
                                # Handle NaN values
                                try:
                                    if np.isnan(current_score):
                                        current_score = 0.0
                                except (TypeError, ValueError):
                                    pass
                                
                                # Set valid score
                                validated_score = float(max(0.0, min(1.0, current_score)))
                                match_item["match_score"] = validated_score
                                match_item["similarity_score"] = validated_score
                                
                                logger.debug(f"Component {idx}, matched_with {match_idx}: Ensured match_score = {validated_score}")
                        
                        # Continue with existing processing...
                        match_percentage = str(int(round(original_match_score * 100)))
                        similarity_score = round(original_match_score, 4)
                        
                        # Determine library source based on match_status from three-stage matching
                        match_status_from_result = result.get("match_status", {})
                        library_source = match_status_from_result.get("match_status", "No Match")
                        
                        # Map old format to new constants if needed
                        if library_source == "Client Library":
                            library_source = "CLIENT_LIBRARY"
                        elif library_source == "GreenStory Library":
                            library_source = "GREENSTORY_LIBRARY"
                        
                        # ENSURE supplier_info exists and has correct match status
                        if not selected.get("supplier_info"):
                            # Create minimal supplier_info if missing
                            selected["supplier_info"] = {
                                "primary_supplier": {
                                    "selected": {
                                        "facility_details": [],
                                        "supplier_id": None,
                                        "is_supplier_changes": True,  # Fallback always true
                                        "supplier_by_admin": False  # Fallback not from admin
                                    },
                                    "matched_with": []
                                },
                                "secondary_suppliers": [],
                                "match_status": {
                                    "match_percentage": match_percentage,
                                    "match_status": library_source
                                }
                            }
                        else:
                            # Update existing supplier_info match status
                            supplier_info = selected["supplier_info"]
                            if "match_status" in supplier_info:
                                supplier_info["match_status"]["match_percentage"] = match_percentage
                                supplier_info["match_status"]["match_status"] = library_source
                        
                        # Set component-level match_status with correct constant names
                        result["match_status"] = {
                            "match_status": library_source,
                            "percentage": similarity_score
                        }
                        
                        # Clean up processing-only fields from selected ONLY (not from matched_with)
                        # IMPORTANT: keep match_score and similarity_score intact so
                        # match selection and reporting remain correct.
                        selected.pop("match_rank", None)
                        selected.pop("selection_reason", None)

            # CRITICAL FIX: Apply facility details safety check
            current_stage = "Facility Details Safety Check"
            logger.info("PHASE 6: Applying facility details safety check...")

            # Build fetched_facility_ids from already-populated facility_details in enriched_results
            fetched_facility_ids = set()
            try:
                for res in (enriched_results or []):
                    if not res or not isinstance(res, dict):
                        continue
                    # primary
                    sel = res.get("selected", {})
                    si = sel.get("supplier_info", {}) if isinstance(sel.get("supplier_info"), dict) else {}
                    prim = si.get("primary_supplier", {}).get("selected", {})
                    sid = prim.get("supplier_id")
                    fac = prim.get("facility_details", [])
                    if sid and fac and len(fac) > 0:
                        fetched_facility_ids.add(str(sid).strip())
                    # matched_with
                    for mw in (res.get("matched_with") or []):
                        if not isinstance(mw, dict):
                            continue
                        m_si = mw.get("supplier_info", {}) if isinstance(mw.get("supplier_info"), dict) else {}
                        m_prim = m_si.get("primary_supplier", {}).get("selected", {})
                        m_sid = m_prim.get("supplier_id")
                        m_fac = m_prim.get("facility_details", [])
                        if m_sid and m_fac and len(m_fac) > 0:
                            fetched_facility_ids.add(str(m_sid).strip())
            except Exception:
                logger.exception("Failed computing fetched_facility_ids from enriched_results")

            enriched_results = await ensure_facility_details_populated(enriched_results, fetched_facility_ids=fetched_facility_ids)

            # PHASE 6.5: Comprehensive facility validation and fixing
            current_stage = "Comprehensive Facility Validation and Fixing"
            logger.info("PHASE 6.5: Running comprehensive facility validation and fixing...")
            
            try:
                enriched_results = await validate_and_fix_missing_facilities(enriched_results, request=request, client_suppliers_full=client_suppliers_full)
            except Exception as e:
                logger.exception(f"PHASE 6.5: Comprehensive facility validation failed: {e}")

            # Step 4: Enhanced stats with fuzzy fallback tracking
            current_stage = "Statistics Calculation with Fuzzy Fallback"
            with PerformanceTimer("Statistics Calculation with Fuzzy Fallback", "processing"):
                safe_enriched = [r for r in (enriched_results or []) if isinstance(r, dict)]
                total_components = len(extracted_components or [])
                
                # Count components with proper supplier_info structure
                components_with_suppliers = 0
                components_with_matched_with_suppliers = 0
                stage1_matches = 0
                stage2_matches = 0
                stage3_matches = 0
                fallback_matches = 0
                
                # NEW: Fuzzy fallback statistics
                fuzzy_fallback_matches = 0
                client_api_fallback_matches = 0
                admin_fallback_matches = 0
                no_match_components = 0
                
                # Track match quality
                high_quality_matches = 0  # > 80% match
                medium_quality_matches = 0  # 60-80% match
                low_quality_matches = 0  # < 60% match
                
                for r in safe_enriched:
                    # Count components with supplier_info
                    has_supplier_info = False
                    match_percentage = 0
                    
                    if isinstance(r.get("selected"), dict) and r["selected"].get("supplier_info"):
                        supplier_info = r["selected"]["supplier_info"]
                        if isinstance(supplier_info, dict) and supplier_info.get("primary_supplier", {}).get("selected"):
                            selected_supplier = supplier_info["primary_supplier"]["selected"]
                            if selected_supplier.get("supplier_id"):
                                components_with_suppliers += 1
                                has_supplier_info = True
                            
                            # Get match percentage for quality tracking
                            match_status = supplier_info.get("match_status", {})
                            if match_status.get("match_percentage"):
                                try:
                                    match_percentage = int(match_status["match_percentage"])
                                except (ValueError, TypeError):
                                    match_percentage = 0
                    
                    # Count matched_with components with supplier_info
                    if r.get("matched_with") and isinstance(r["matched_with"], list):
                        for matched_comp in r["matched_with"]:
                            if isinstance(matched_comp, dict) and matched_comp.get("supplier_info"):
                                matched_supplier_info = matched_comp["supplier_info"]
                                if isinstance(matched_supplier_info, dict) and matched_supplier_info.get("primary_supplier", {}).get("selected"):
                                    selected_matched = matched_supplier_info["primary_supplier"]["selected"]
                                    if selected_matched.get("supplier_id"):
                                        components_with_matched_with_suppliers += 1
                    
                    # Categorize match quality
                    if has_supplier_info:
                        if match_percentage >= 80:
                            high_quality_matches += 1
                        elif match_percentage >= 60:
                            medium_quality_matches += 1
                        else:
                            low_quality_matches += 1
                    
                    # Count by match source and detect fuzzy fallback types
                    match_source = r.get("match_source", "")
                    match_status = r.get("match_status", {}).get("match_status", "")
                    
                    # Check if component has supplier but low original match score - indicates fallback
                    is_likely_fallback = False
                    if has_supplier_info and match_percentage > 0:
                        # Check if this might be a fuzzy fallback by looking at match percentage vs original score
                        component_match_percentage = r.get("match_status", {}).get("percentage", 0)
                        if isinstance(component_match_percentage, (int, float)):
                            component_match_score = component_match_percentage * 100
                            # If supplier_info match_percentage is significantly different from component match score
                            # it might indicate a fuzzy fallback was applied
                            if abs(match_percentage - component_match_score) > 20:
                                is_likely_fallback = True
                    
                    # Categorize matches
                    if "Stage 1" in match_source:
                        stage1_matches += 1
                    elif "Stage 2" in match_source:
                        stage2_matches += 1
                    elif "Stage 3" in match_source:
                        stage3_matches += 1
                    elif "fallback" in match_source.lower():
                        fallback_matches += 1
                        
                        # Detect specific fallback types
                        if "CLIENT_LIBRARY" in match_source.lower():
                            client_api_fallback_matches += 1
                            fuzzy_fallback_matches += 1
                        elif "admin_suppliers_fallback" in match_source.lower():
                            admin_fallback_matches += 1
                            fuzzy_fallback_matches += 1
                    elif match_status == "GreenStory Library" and has_supplier_info and is_likely_fallback:
                        # Potential fuzzy fallback to admin suppliers
                        fuzzy_fallback_matches += 1
                        admin_fallback_matches += 1
                    elif match_status == "No Match":
                        no_match_components += 1
                
                # Calculate rates
                overall_rate = f"{(components_with_suppliers / total_components * 100):.1f}%" if total_components else "0%"
                matched_with_rate = f"{(components_with_matched_with_suppliers / total_components * 100):.1f}%" if total_components else "0%"
                fuzzy_fallback_rate = f"{(fuzzy_fallback_matches / total_components * 100):.1f}%" if total_components else "0%"
                high_quality_rate = f"{(high_quality_matches / total_components * 100):.1f}%" if total_components else "0%"
                
                match_summary = {
                    "total_components": total_components,
                    
                    # Stage-based matching
                    "stage1_matches": stage1_matches,
                    "stage2_matches": stage2_matches, 
                    "stage3_matches": stage3_matches,
                    "fallback_matches": fallback_matches,
                    
                    # Fuzzy fallback tracking
                    "fuzzy_fallback_matches": fuzzy_fallback_matches,
                    "client_api_fallback_matches": client_api_fallback_matches,
                    "admin_fallback_matches": admin_fallback_matches,
                    "no_match_components": no_match_components,
                    
                    # Supplier coverage
                    "components_with_suppliers": components_with_suppliers,
                    "components_with_matched_with_suppliers": components_with_matched_with_suppliers,
                    
                    # Quality metrics
                    "high_quality_matches": high_quality_matches,  # >= 80%
                    "medium_quality_matches": medium_quality_matches,  # 60-80%
                    "low_quality_matches": low_quality_matches,  # < 60%
                    
                    # Rates
                    "overall_match_rate": overall_rate,
                    "matched_with_supplier_rate": matched_with_rate,
                    "fuzzy_fallback_rate": fuzzy_fallback_rate,
                    "high_quality_rate": high_quality_rate,
                }

            logging.info("SUCCESS: Enhanced 3-stage BOM matching completed with fuzzy fallback")
            logging.info("FINAL STATS: %s", match_summary)
            logging.info(f"SUPPLIER COVERAGE: {components_with_suppliers}/{total_components} components have suppliers ({overall_rate})")
            logging.info(f"MATCHED_WITH SUPPLIER COVERAGE: {components_with_matched_with_suppliers}/{total_components} matched_with components have suppliers ({matched_with_rate})")
            logging.info(f"FUZZY FALLBACK COVERAGE: {fuzzy_fallback_matches}/{total_components} components matched via fuzzy fallback ({fuzzy_fallback_rate})")
            logging.info(f"  - Client API fallback: {client_api_fallback_matches}")
            logging.info(f"  - Admin DB fallback: {admin_fallback_matches}")

            with suppress(Exception):
                print_performance_report()

            # Step 5: response + domain webhook
            response_data = {
                "product_details": product_details,
                "components": enriched_results
            }

            # Run variants extraction pipeline using Textract-produced PDFs (processed_pdf_paths) if available
            try:
                ocr_text = ""
                processed_pdf_paths = base_response.get('processed_pdf_paths') if isinstance(base_response, dict) else None
                # Prefer Textract output PDFs returned by run_bom_lookup
                if processed_pdf_paths and isinstance(processed_pdf_paths, list) and len(processed_pdf_paths) > 0:
                    try:
                        import fitz, io
                        pages = []
                        for ppath in processed_pdf_paths:
                            try:
                                doc = fitz.open(ppath)
                                per_page = []
                                for page in doc:
                                    try:
                                        t = page.get_text()
                                        if t:
                                            per_page.append(t)
                                    except Exception:
                                        continue
                                doc.close()
                                if per_page:
                                    pages.append('\n'.join(per_page))
                            except Exception as e:
                                logger.warning(f"Failed reading processed PDF {ppath}: {e}")
                        ocr_text = '\n\n'.join(pages)
                    except Exception as e:
                        logger.warning(f"Failed to extract text from processed PDF paths: {e}")

                # Fallback to extracting text from pdf_bytes if processed paths not available
                if not ocr_text and pdf_bytes:
                    try:
                        import fitz, io
                        pdf_stream = io.BytesIO(pdf_bytes)
                        doc = fitz.open(stream=pdf_stream.read(), filetype='pdf')
                        pages_text = []
                        for page in doc:
                            try:
                                t = page.get_text()
                                if t:
                                    pages_text.append(t)
                            except Exception:
                                continue
                        doc.close()
                        ocr_text = "\n\n".join(pages_text)
                    except Exception as e:
                        logger.warning(f"Fallback: failed to extract text from pdf_bytes: {e}")

                if ocr_text and ocr_text.strip():
                    try:
                        logger.info(f"[VARIANTS] OCR text length: {len(ocr_text)}, attempting variants extraction...")
                        import variants as variants_mod
                        variants_output = await variants_mod.process_pdf_text_workflow(ocr_text, headers=fwd_headers)
                        if not isinstance(variants_output, dict):
                            logger.warning(f"[VARIANTS] Unexpected variants_output type: {type(variants_output)}, converting to dict")
                            variants_output = {"variants": []}
                        else:
                            logger.info(f"[VARIANTS] OK Successfully got variants. Keys: {variants_output.keys()}")
                            if "product_variants_details" in variants_output:
                                pvd = variants_output.get("product_variants_details", {})
                                logger.info(f"[VARIANTS] OK product_variants_details present. Variants count: {len(pvd.get('variants', []))}")
                    except Exception as e:
                        logger.exception(f"[VARIANTS] Pipeline failed: {e}")
                        variants_output = {"variants": []}
                else:
                    logger.warning(f"[VARIANTS] ✗ OCR text empty or whitespace-only. Length: {len(ocr_text) if ocr_text else 0}")
                    variants_output = {"variants": []}
            except Exception as e:
                logger.warning(f"Failed to run variants extraction: {e}")
                variants_output = {"variants": []}
            
            category = extract_category_names(response_data)
            # breakpoint()
            token = fwd_headers.get("authorization", "")

            lca_base_url=os.getenv("LCA_DOMAIN", "").strip() or None
            nps_base_url=os.getenv("NPS_BASE_URL", "").strip() or None
            # breakpoint()
            tree_final = process_bom_json(response_data, token, nps_auth=fwd_headers, lca_base_url=lca_base_url, nps_base_url=nps_base_url)
            
            resp = await make_selected_response_async(tree_final, top_k=12, guidance="prefer speed", category_info=category)
            
            print(type(tree_final))   # List hona chahiye
            print(type(resp))         # Dict hona chahiye
            print(resp.keys())        # 'selected' key hai ya nahi
            build_process_out = {
                "all_responses": tree_final,    # List
                "process_tech": resp            # Dict
            }
            traverse_final_3 = build_process_output(build_process_out)

            
            
            import re  # for tree key detection

            def _insert_kv_after(d: dict, anchor_key: str, new_key: str, new_value):
                if not isinstance(d, dict):
                    return d  # Dict expected
                out = {}
                inserted = False
                for k, v in d.items():
                    out[k] = v
                    if k == anchor_key:
                        out[new_key] = new_value
                        inserted = True
                if not inserted:
                    out[new_key] = new_value
                return out

            # NEW: batch insert multiple keys after anchor in order
            def _insert_many_after(d: dict, anchor_key: str, items):
                if not isinstance(d, dict):
                    return d
                out = {}
                inserted = False
                for k, v in d.items():
                    out[k] = v
                    if k == anchor_key:
                        for nk, nv in items:
                            out[nk] = nv
                        inserted = True
                if not inserted:
                    for nk, nv in items:
                        out[nk] = nv
                return out

            def _build_tree_guid_index(tree_final):
                """
                Map: component_code -> { 'tree1': extracted_guid, 'tree2': extracted_guid, ... }
                tree_final ka source: tree.aggregate_trees_per_component(...)
                """
                idx = {}
                for entry in (tree_final or []):
                    comp = (entry.get("component_data") or {})
                    code = str(comp.get("component_code") or "").strip()
                    if not code:
                        continue
                    per_tree = {}
                    for k, v in entry.items():
                        if isinstance(k, str) and k.startswith("tree") and isinstance(v, dict):
                            per_tree[k] = v.get("extracted_guid")
                    if per_tree:
                        idx[code] = per_tree
                return idx

            def _pick_template_chain_guid_from_component(comp: dict) -> str | None:
                """
                Component record se templateChainNode_guid nikaalo.
                Same logic jaisa tree._pick_chain_guid karta hai (component.selected bhi dekhe).
                """
                ex = comp.get("extracted", {}) if isinstance(comp, dict) else {}
                sel = comp.get("selected", {}) if isinstance(comp, dict) else {}

                # preferred: extracted block
                chain = (
                    ex.get("templateChainNode_guid")
                    or ex.get("template_chain_node_guid")
                    or ex.get("templateChainNodeGuid")
                )
                if not chain and isinstance(sel, dict):
                    chain = (
                        sel.get("templateChainNode_guid")
                        or sel.get("template_chain_node_guid")
                        or sel.get("templateChainNodeGuid")
                    )
                # normalize to string (handle list/CSV just in case)
                if isinstance(chain, list):
                    return chain[0] if chain else None
                if isinstance(chain, str):
                    # if CSV "a,b", pick first (a)
                    return chain.split(",")[0].strip() if "," in chain else chain.strip()
                return None
            tree_guid_index = _build_tree_guid_index(tree_final)

            def inject_process_tech_inline(enriched_results, traverse_final_3, tree_guid_index):
                """
                Sirf 'upstream' inject karta hai:
                upstream = [
                    { templateChainNode_guid, component_template_id, process_technologies }, ...
                ]
                Aur 'selected' se 'tree1', 'tree2', ... keys ko remove kar deta hai (duplicate avoid).
                """
                if not isinstance(traverse_final_3, dict):
                    return enriched_results

                tech_map = traverse_final_3.get("results", {}) or {}
                
                for code, entry in tech_map.items():
                    # Iterate over all trees (tree1, tree2, ...)
                    for tree_key, tree_data in entry.items():
                        if isinstance(tree_data, dict) and tree_key.startswith("tree"):
                            # Get the component_id from the tree
                            component_id = tree_data.get("component_id")
                            if component_id:
                                # Update the tech_map with the correct component_id associated with the component_template_id
                                entry[tree_key]["component_id"] = component_id
                                
                tree_key_re = re.compile(r"^tree\d+$")

                for idx, comp in enumerate(enriched_results or []):
                    try:
                        ex = comp.get("extracted", {}) if isinstance(comp, dict) else {}
                        comp_code = str(
                            ex.get("component_code")
                            or ex.get("Component_code")
                            or ""
                        ).strip()
                        if not comp_code:
                            continue

                        tech_entry = tech_map.get(comp_code)
                        if not tech_entry or not isinstance(tech_entry, dict):
                            continue

                        # Collect per-tree process_technologies
                        tree_items = []
                        for k, v in tech_entry.items():
                            if tree_key_re.match(k) and isinstance(v, dict):
                                pt_list = v.get("process_technologies")
                                if isinstance(pt_list, list):
                                    tree_items.append((k, pt_list))

                        sel = comp.get("selected")
                        if not isinstance(sel, dict):
                            continue

                        # Remove any existing treeN keys to avoid duplicates
                        keys_to_remove = [k for k in list(sel.keys()) if isinstance(k, str) and tree_key_re.match(k)]
                        for k in keys_to_remove:
                            sel.pop(k, None)

                        # Sort: tree1, tree2, ...
                        def _tree_num(tk: str) -> int:
                            try:
                                return int(tk.replace("tree", ""))
                            except Exception:
                                return 99999
                        tree_items.sort(key=lambda kv: _tree_num(kv[0]))

                        # Build 'upstream'
                        per_tree_guids = (tree_guid_index or {}).get(comp_code, {})  # {'tree1': guid, ...}
                        chain_guid = _pick_template_chain_guid_from_component(comp)

                        upstream = []
                        if tree_items:
                            for tk, pt_list in tree_items:
                                ct_guid = per_tree_guids.get(tk)
                                component_id = tech_entry.get(tk, {}).get("component_id", 00)
                                upstream.append({
                                    "templateChainNode_guid": chain_guid,
                                    "component_template_id": ct_guid,
                                    "component_id":component_id,
                                    "process_technologies": pt_list
                                })
                        else:
                            # Fallback: legacy flat list if present (single upstream entry)
                            pt = tech_entry.get("process_technologies")
                            if isinstance(pt, list):
                                upstream.append({
                                    "templateChainNode_guid": chain_guid,
                                    "component_template_id": None,
                                    "component_id":component_id,
                                    "process_technologies": pt
                                })

                        # Inject/replace 'upstream' right after supplier_info (or append if not found)
                        comp["selected"] = _insert_kv_after(sel, "supplier_info", "upstream", upstream)

                    except Exception as e:
                        print(f"inject_process_tech_inline failed at index {idx}: {e}")

                return enriched_results


            
            # try:
            #     # enriched_results = inject_process_tech_inline(enriched_results, traverse_final_3)
            #     enriched_results = inject_process_tech_inline(enriched_results, traverse_final_3, tree_guid_index)
            # except Exception as e:
            #     logger.warning(f"Failed injecting process_technologies inline: {e}")
            tree_guid_index = _build_tree_guid_index(tree_final)

            try:
                enriched_results = inject_process_tech_inline(enriched_results, traverse_final_3, tree_guid_index)
            except Exception as e:
                logger.warning(f"Failed injecting process_technologies inline: {e}")


            # Now rebuild response_data so webhook me inline process_technologies jaye
            response_data = {
                "product_details": product_details,
                "components": enriched_results
            }
            # FINAL SANITIZATION: Ensure no `facility_details` is ever None (force to list)
            def _sanitize_facility_details_in_components(comps):
                if not isinstance(comps, list):
                    return comps
                for comp in comps:
                    if not isinstance(comp, dict):
                        continue
                    # selected -> supplier_info -> primary_supplier -> selected -> facility_details
                    try:
                        sel = comp.get('selected') if isinstance(comp.get('selected'), dict) else None
                        if sel:
                            si = sel.get('supplier_info') if isinstance(sel.get('supplier_info'), dict) else None
                            if si:
                                # primary
                                prim = si.get('primary_supplier', {}).get('selected', {})
                                if isinstance(prim, dict):
                                    fac = prim.get('facility_details')
                                    if fac is None:
                                        prim['facility_details'] = []
                                    elif not isinstance(fac, list):
                                        try:
                                            prim['facility_details'] = list(fac)
                                        except Exception:
                                            prim['facility_details'] = [fac]

                                # matched_with entries inside supplier_info
                                for mw in (si.get('matched_with') or []):
                                    if isinstance(mw, dict):
                                        mprim = mw.get('primary_supplier', {}).get('selected', {})
                                        if isinstance(mprim, dict):
                                            mfac = mprim.get('facility_details')
                                            if mfac is None:
                                                mprim['facility_details'] = []
                                            elif not isinstance(mfac, list):
                                                try:
                                                    mprim['facility_details'] = list(mfac)
                                                except Exception:
                                                    mprim['facility_details'] = [mfac]

                    except Exception:
                        # Defensive: do not fail the pipeline on sanitization
                        logger.exception('Sanitization of facility_details failed for a component')
                return comps

            # Apply sanitization to enriched_results/components
            try:
                response_data['components'] = _sanitize_facility_details_in_components(response_data.get('components', []))
            except Exception:
                logger.exception('Failed to apply final facility_details sanitization')
            # breakpoint()
            # Always send success regardless of matching quality
            # Only fail on actual errors (API failures, DB failures, etc.)
            
            # PHASE 7: Ensure all match scores are present
            current_stage = "Match Score Validation"
            logger.info("PHASE 7: Ensuring all match scores are present...")
            enriched_results = ensure_match_score_in_matched_with(enriched_results)
            
            # PHASE 8: Fill missing/null/zero similarity scores with mean
            current_stage = "Similarity Score Mean Fill"
            logger.info("PHASE 8: Filling missing/null/zero similarity scores with mean...")
            enriched_results = fill_missing_similarity_scores_with_mean(enriched_results)
            
            # PHASE 9: Final facility details sanity check
            current_stage = "Final Facility Sanity Check"
            logger.info("PHASE 9: Running final facility details sanity check...")
            final_facility_sanity_check(enriched_results)
            
            # Extract file URLs and document_ids from request_data
            result = get_pdf_and_excel(request_data)
            if result is None:
                result = {"pdf": None, "excel": None}
            
            # CRITICAL: Generate variants from product_details if OCR variants are empty
            # This is the fallback when OCR text doesn't contain sufficient variant information
            logger.info("PHASE 10A: Checking if variants need to be generated from product_details...")
            
            # Check if variants_output has any variants
            has_variants = False
            if isinstance(variants_output, dict):
                if "product_variants_details" in variants_output:
                    has_variants = len(variants_output.get("product_variants_details", {}).get("variants", [])) > 0
                elif "variants" in variants_output:
                    has_variants = len(variants_output.get("variants", [])) > 0
            
            logger.info(f"[PHASE 10A] OCR variants count: {len(variants_output.get('product_variants_details', {}).get('variants', [])) if isinstance(variants_output.get('product_variants_details'), dict) else len(variants_output.get('variants', []) if isinstance(variants_output.get('variants'), list) else [])}")
            
            # If OCR variants empty, generate from product_details
            if not has_variants and product_details:
                logger.info(f"[PHASE 10A] OCR variants empty. Attempting to generate from product_details ({len(product_details)} products)...")
                
                # Take the first product as the source for variant generation
                source_product = product_details[0] if isinstance(product_details, list) else {}
                if isinstance(source_product, dict):
                    selected = source_product.get('selected', {})
                    if isinstance(selected, dict):
                        product_name = selected.get('name', '')
                        product_weight = selected.get('weight', '')
                        product_uom = selected.get('uom_id', '')
                        
                        # Get variant attributes from product
                        size_str = selected.get('variation_attribute_size', '')
                        color_str = selected.get('variation_attribute_colour', '')
                        
                        logger.info(f"[PHASE 10A] Source product: name='{product_name}', weight={product_weight}")
                        logger.info(f"[PHASE 10A] Size attribute: '{size_str}', Color attribute: '{color_str}'")
                        
                        # Generate variant combinations
                        if size_str or color_str:
                            from itertools import product as itertools_product
                            
                            # Parse size values
                            sizes = [s.strip() for s in str(size_str).split(',') if s.strip()]
                            colors = [c.strip() for c in str(color_str).split(',') if c.strip()]
                            
                            # If we have at least one dimension, create variants
                            if sizes or colors:
                                sizes = sizes if sizes else ['']
                                colors = colors if colors else ['']
                                
                                generated_variants = []
                                for idx, (size, color) in enumerate(itertools_product(sizes, colors)):
                                    generated_variants.append({
                                        'id': idx,
                                        'name': product_name,  # Fill product name
                                        'weight': str(product_weight) if product_weight else '0',
                                        'uom': product_uom or 'kg(s)',
                                        'sku': f"{selected.get('sku', 'UNKNOWN')}-{size}-{color}".replace('--', '-').strip('-'),
                                        'variation_attribute_size': size,
                                        'variation_attribute_colour': color,
                                        'attributes': [
                                            {'attribute_name': 'Size', 'attribute_value': size, 'attribute_id': 5} if size else None,
                                            {'attribute_name': 'Colour', 'attribute_value': color, 'attribute_id': 4} if color else None
                                        ]
                                    })
                                    # Remove None attributes
                                    generated_variants[-1]['attributes'] = [a for a in generated_variants[-1]['attributes'] if a]
                                
                                logger.info(f"[PHASE 10A] Generated {len(generated_variants)} variants from product attributes")
                                
                                # Replace empty variants_output with generated variants
                                variants_output = {
                                    "variants": generated_variants,
                                    "product_variants_details": {
                                        "variants": generated_variants,
                                        "attributes": []
                                    }
                                }
                                logger.info(f"[PHASE 10A] OK Created variants_output with {len(generated_variants)} variants")
            
            # CRITICAL: Fill variant name and weight from product metadata BEFORE sending to webhook
            # This ensures all variants have non-empty name and weight fields using product-level fallbacks
            current_stage = "Variant Name/Weight Filling"
            logger.info("PHASE 10B: Filling missing variant name/weight from product metadata...")
            logger.info(f"[PHASE 10B] product_details count: {len(product_details) if isinstance(product_details, list) else 'NOT A LIST'}")
            logger.info(f"[PHASE 10B] variants_output keys: {variants_output.keys() if isinstance(variants_output, dict) else 'NOT A DICT'}")
            
            # ABSOLUTE SANITY CHECK: Log product_details structure
            if isinstance(product_details, list) and len(product_details) > 0:
                first_prod = product_details[0]
                if isinstance(first_prod, dict):
                    logger.info(f"[PHASE 10B] First product structure keys: {first_prod.keys()}")
                    selected = first_prod.get('selected', {})
                    if isinstance(selected, dict):
                        logger.info(f"[PHASE 10B] First product.selected keys: {selected.keys()}")
                        logger.info(f"[PHASE 10B] First product.selected.name = '{selected.get('name')}'")
                        logger.info(f"[PHASE 10B] First product.selected.weight = '{selected.get('weight')}'")
            else:
                logger.warning(f"[PHASE 10B] *** WARNING: product_details is empty or not a list ***")
            
            def _fill_variant_name_weight_from_products(product_details, variants_data):
                """
                Fill missing variant name and weight from product-level metadata.
                This is the authoritative source since main.py has full product context.
                """
                logger.debug(f"[VARIANT FILL] Function called with variants_data type={type(variants_data)}")
                
                if not isinstance(variants_data, dict):
                    logger.warning(f"[VARIANT FILL] variants_data is not a dict: {type(variants_data)}")
                    return variants_data
                
                if 'variants' not in variants_data:
                    logger.warning(f"[VARIANT FILL] 'variants' key not in variants_data. Keys: {variants_data.keys()}")
                    return variants_data
                
                variants_list = variants_data.get('variants', [])
                if not isinstance(variants_list, list):
                    logger.warning(f"[VARIANT FILL] variants_list is not a list: {type(variants_list)}")
                    return variants_data
                
                logger.info(f"[VARIANT FILL] Processing {len(variants_list)} variants")
                
                # Extract product-level name, weight and claims from product_details
                product_name = ""
                product_weight = ""
                product_uom = ""
                product_claims = None

                def _is_placeholder_value(val, field="generic"):
                    """Return True if val should be treated as empty/placeholder.

                    field can be 'weight' or 'name' or 'generic' to apply heuristics.
                    """
                    if val is None:
                        return True
                    # numeric zero should be considered placeholder for weight
                    if isinstance(val, (int, float)):
                        if field == "weight" and float(val) == 0.0:
                            return True
                        return False

                    s = str(val).strip()
                    if s == "":
                        return True
                    low = s.lower()

                    common_placeholders = {"0", "0.0", "0.00", "n/a", "na", "unknown", "none", "-", "--"}
                    if low in common_placeholders:
                        return True

                    if field == "name":
                        name_placeholders = {"default", "untitled", "variant", "variants", "product"}
                        if low in name_placeholders:
                            return True

                    if field == "weight":
                        # strip unit-like chars and attempt to parse numeric
                        cleaned = ''.join(ch for ch in low if (ch.isdigit() or ch in '.-'))
                        if cleaned == "":
                            return True
                        try:
                            f = float(cleaned)
                            if f == 0.0:
                                return True
                        except Exception:
                            # if not parseable, but it's one of common placeholders treat as placeholder
                            if low in common_placeholders:
                                return True

                    return False

                def _split_weight_and_uom(val, fallback_uom=None):
                    """Robustly split weight string into (number_str, uom_str).

                    Handles values like '0.370 kg', '0,370kg', numeric types, and trims non-breaking spaces.
                    """
                    if val is None:
                        return ("", fallback_uom or "")
                    # If already numeric
                    if isinstance(val, (int, float)):
                        return (str(val), fallback_uom or "")

                    s = str(val).strip()
                    if not s:
                        return ("", fallback_uom or "")

                    # Normalize unicode spaces and commas used as decimal separators
                    s = s.replace('\u00A0', ' ').replace('\u202f', ' ').replace('\xa0', ' ')
                    s = s.replace('\u2009', ' ')
                    s = s.replace(',', '.')

                    # Remove surrounding parentheses and stray characters
                    s = s.strip().strip('()')

                    import re
                    # Look for a floating number (with optional sign) anywhere
                    m = re.search(r"[+-]?\d+(?:\.\d+)?", s)
                    if m:
                        num = m.group(0)
                        unit = s[m.end():].strip()
                        # If unit is empty or looks like just '/', try to use fallback
                        if not unit:
                            unit = fallback_uom or ""
                        return (num, unit)

                    # No number found: return original (trimmed) as weight and fallback uom
                    return (s, fallback_uom or "")

                logger.debug(f"[VARIANT FILL] product_details type: {type(product_details)}, count: {len(product_details) if isinstance(product_details, list) else 'N/A'}")
                
                if isinstance(product_details, list):
                    for prod_idx, product in enumerate(product_details):
                        if not isinstance(product, dict):
                            continue
                        
                        logger.debug(f"[VARIANT FILL] Checking product {prod_idx}, keys: {product.keys()}")
                        
                        # Prefer extracted data as the authoritative source, then matched_with, then selected
                        extracted = product.get('extracted', {})
                        matched_with = product.get('matched_with', {})
                        selected = product.get('selected', {})

                        # Name: extracted -> matched_with -> selected
                        if not product_name:
                            if isinstance(extracted, dict):
                                product_name = extracted.get('name') or ""
                                if product_name:
                                    logger.info(f"[VARIANT FILL] OK Found product name from extracted: '{product_name}'")

                        if not product_name:
                            if isinstance(matched_with, dict):
                                product_name = matched_with.get('name') or ""
                                if product_name:
                                    logger.info(f"[VARIANT FILL] OK Found product name from matched_with: '{product_name}'")

                        if not product_name:
                            if isinstance(selected, dict):
                                product_name = selected.get('name') or ""
                                if product_name:
                                    logger.info(f"[VARIANT FILL] OK Found product name from selected: '{product_name}'")

                        # Weight: extracted -> matched_with -> selected. When extracted provides a string like '0.370 kg', split number and uom.
                        if isinstance(extracted, dict):
                            weight_val = extracted.get('weight')
                            uom_candidate = extracted.get('uom') or extracted.get('uom_id') or None
                            if weight_val:
                                w, u = _split_weight_and_uom(weight_val, fallback_uom=uom_candidate)
                                if w:
                                    product_weight = w
                                    if u:
                                        product_uom = u
                                    logger.info(f"[VARIANT FILL] OK Found product weight from extracted: '{product_weight}' uom='{product_uom}'")

                        if not product_weight and isinstance(matched_with, dict):
                            weight_val = matched_with.get('weight')
                            if weight_val is not None:
                                w, u = _split_weight_and_uom(weight_val, fallback_uom=matched_with.get('uom') or matched_with.get('uom_id'))
                                if w:
                                    product_weight = w
                                    if u and not product_uom:
                                        product_uom = u
                                    logger.info(f"[VARIANT FILL] OK Found product weight from matched_with: '{product_weight}' uom='{product_uom}'")

                        if not product_weight and isinstance(selected, dict):
                            weight_val = selected.get('weight')
                            if weight_val is not None:
                                w, u = _split_weight_and_uom(weight_val, fallback_uom=selected.get('uom') or selected.get('uom_id'))
                                if w:
                                    product_weight = w
                                    if u and not product_uom:
                                        product_uom = u
                                    logger.info(f"[VARIANT FILL] OK Found product weight from selected: '{product_weight}' uom='{product_uom}'")

                        # Try to get UOM if still empty: extracted -> matched_with -> selected
                        if not product_uom:
                            if isinstance(extracted, dict):
                                product_uom = extracted.get('uom') or extracted.get('uom_id') or product_uom
                        if not product_uom and isinstance(matched_with, dict):
                            product_uom = matched_with.get('uom') or matched_with.get('uom_id') or product_uom
                        if not product_uom and isinstance(selected, dict):
                            product_uom = selected.get('uom') or selected.get('uom_id') or product_uom

                        # Try to get claims (prefer extracted -> matched_with -> selected)
                        if product_claims is None:
                            if isinstance(extracted, dict):
                                product_claims = extracted.get('claims') or product_claims
                            if product_claims is None and isinstance(matched_with, dict):
                                product_claims = matched_with.get('claims') or product_claims
                            if product_claims is None and isinstance(selected, dict):
                                product_claims = selected.get('claims') or product_claims

                        # Stop searching once we have both name and weight
                        if product_name and product_weight:
                            logger.info(f"[VARIANT FILL] OK Found all product metadata, stopping search after product {prod_idx}")
                            break
                
                # Fill each variant's missing name and weight
                variants_filled_name = 0
                variants_filled_weight = 0
                
                for var_idx, variant in enumerate(variants_list):
                    if not isinstance(variant, dict):
                        logger.warning(f"[VARIANT FILL] Variant {var_idx} is not a dict: {type(variant)}")
                        continue
                    
                    # Fill name if missing or empty
                    current_name = variant.get('name', '')
                    if _is_placeholder_value(current_name, field='name'):
                        if product_name and not _is_placeholder_value(product_name, field='name'):
                            variant['name'] = product_name
                            variants_filled_name += 1
                            logger.debug(f"[VARIANT FILL] Variant {var_idx}: Filled name='{product_name}'")
                        else:
                            # Fallback: generate from SKU or attributes
                            sku = variant.get('sku', '')
                            size = variant.get('variation_attribute_size', '')
                            color = variant.get('variation_attribute_colour', '')
                            generated_name = sku or f"Variant-{size}-{color}".strip('-').replace('--', '-')
                            variant['name'] = generated_name
                            variants_filled_name += 1
                            logger.debug(f"[VARIANT FILL] Variant {var_idx}: Generated name='{generated_name}'")
                    
                    # Fill weight if missing or empty
                    current_weight = variant.get('weight', '')
                    if _is_placeholder_value(current_weight, field='weight'):
                        if product_weight and not _is_placeholder_value(product_weight, field='weight'):
                            variant['weight'] = product_weight
                            if product_uom and not variant.get('uom'):
                                variant['uom'] = product_uom
                            variants_filled_weight += 1
                            logger.debug(f"[VARIANT FILL] Variant {var_idx}: Filled weight='{product_weight}'")
                        else:
                            # Fallback: set to "0"
                            variant['weight'] = "0"
                            variants_filled_weight += 1
                            logger.debug(f"[VARIANT FILL] Variant {var_idx}: Set weight='0'")

                    # Fill claims if missing and product has claims
                    try:
                        has_variant_claims = variant.get('claims') is not None and variant.get('claims') != ""
                    except Exception:
                        has_variant_claims = False
                    if not has_variant_claims and product_claims:
                        variant['claims'] = product_claims
                        logger.debug(f"[VARIANT FILL] Variant {var_idx}: Copied product claims to variant")
                
                
                return variants_data
            
            # Apply variant name/weight filling using product metadata
            try:
                logger.info(f"[PHASE 10B] Starting variant filling. variants_output keys: {variants_output.keys() if isinstance(variants_output, dict) else 'N/A'}")
                
                # Handle both legacy ("variants") and new ("product_variants_details") structures
                variant_output_to_fill = None
                if isinstance(variants_output, dict):
                    if "product_variants_details" in variants_output:
                        variant_output_to_fill = variants_output.get("product_variants_details", {})
                        logger.info(f"[PHASE 10B] Using 'product_variants_details' structure")
                    elif "variants" in variants_output:
                        # Legacy structure - wrap it
                        variant_output_to_fill = {"variants": variants_output.get("variants", []), "attributes": variants_output.get("attributes", [])}
                        logger.info(f"[PHASE 10B] Using legacy 'variants' structure, wrapping it")
                
                if variant_output_to_fill:
                    logger.info(f"[PHASE 10B] variant_output_to_fill has {len(variant_output_to_fill.get('variants', []))} variants before filling")
                    
                    _fill_variant_name_weight_from_products(product_details, variant_output_to_fill)
                    
                    logger.info(f"[PHASE 10B] variant_output_to_fill has {len(variant_output_to_fill.get('variants', []))} variants after filling")
                    if variant_output_to_fill.get('variants'):
                        logger.debug(f"[PHASE 10B] First variant after filling: name='{variant_output_to_fill['variants'][0].get('name', 'EMPTY')}', weight='{variant_output_to_fill['variants'][0].get('weight', 'EMPTY')}'")
                    
                    # Always ensure product_variants_details structure is present for webhook
                    variants_output["product_variants_details"] = variant_output_to_fill
                    logger.info(f"[PHASE 10B] OK Ensured product_variants_details is in variants_output")
                else:
                    logger.warning(f"[PHASE 10B] ✗ Could not find variant data structure. variants_output keys: {variants_output.keys() if isinstance(variants_output, dict) else 'NOT A DICT'}")
            except Exception as e:
                logger.exception(f"[PHASE 10B] Failed to fill variant name/weight from product metadata: {e}")
                # Ensure we have at least the basic structure for webhook
                if "product_variants_details" not in variants_output:
                    variants_output["product_variants_details"] = {
                        "variants": variants_output.get("variants", []),
                        "attributes": variants_output.get("attributes", [])
                    }
            
            # Build webhook payload with proper file information
            # Attach product_variants_details into response_data for webhook
            # Prefer the richer structure returned by the variants pipeline; fall back to legacy list
            response_data["product_variants_details"] = variants_output.get(
                "product_variants_details",
                {"variants": variants_output.get("variants", []), "attributes": []}
            )

            webhook_payload = {
                "webhook_url": getattr(request_data, "webhook_url", None),
                "excel": result.get("excel"),
                "pdf": result.get("pdf"),
                "tracking_id": getattr(request_data, "tracking_id", None),
                "status": "success",
                "extracted_data": response_data,
                # "tree final": tree_final, 
                # # "AI": resp,
                # "traverse_final_3": traverse_final_3,
                "reason_of_failure": None
            }
            if getattr(request_data, "webhook_url", None):
                try:
                    fwd_headers = build_webhook_headers_from_request(request)
                    await send_webhook_async(payload=make_json_safe(webhook_payload), headers=fwd_headers, url=request_data.webhook_url)
                except Exception:
                    logging.exception("Domain webhook (success) failed.")

            return webhook_payload

    # ---- Cancellation: let FastAPI stop cleanly; also notify domain webhook if present ----
    except asyncio.CancelledError:
        logging.warning("Request cancelled during stage '%s'.", current_stage, exc_info=True)
        with suppress(Exception):
            print_performance_report()

        # Ensure result is defined for webhook payload
        if 'result' not in locals():
            result = get_pdf_and_excel(request_data)

        webhook_payload = {
            "webhook_url": getattr(request_data, "webhook_url", None),
            "excel": result.get("excel") if result else None,
            "pdf": result.get("pdf") if result else None,
            "tracking_id": getattr(request_data, "tracking_id", None),
            "status": "failed",
                "extracted_data": {
                    "product_details": product_details if isinstance(product_details, list) else [],
                    "components": enriched_results if isinstance(enriched_results, list) else (extracted_components if isinstance(extracted_components, list) else []),
                    "product_variants_details": variants_output.get(
                        "product_variants_details",
                        {"variants": variants_output.get("variants", []), "attributes": []}
                    )
                },
            "reason_of_failure": {
                "type": "CancelledError",
                "message": "Client cancelled the request.",
                "stage": current_stage,
                "traceback": None,
            },
        }
        try:
            if getattr(request_data, "webhook_url", None):
                fwd_headers = build_webhook_headers_from_request(request)
                await send_webhook_async(payload=make_json_safe(webhook_payload), headers=fwd_headers, url=request_data.webhook_url)
        except Exception:
            logging.exception("Domain webhook (cancel) failed.")

        raise

    # ---- Failure: return normalized error; middleware will also send failure telemetry ----
    except Exception as e:
        error_id = getattr(request_data, "tracking_id", None) or str(uuid4())

        # safe partials
        safe_pd = product_details if isinstance(product_details, list) else []
        safe_components = (
            enriched_results if isinstance(enriched_results, list)
            else (extracted_components if isinstance(extracted_components, list) else [])
        )

        logging.exception("ERROR in enhanced BOM matching (stage='%s', trace_id=%s): %s", current_stage, error_id, str(e))
        with suppress(Exception):
            print_performance_report()

        # Ensure result is defined for webhook payload
        if 'result' not in locals():
            result = get_pdf_and_excel(request_data)

        webhook_payload = {
            "webhook_url": getattr(request_data, "webhook_url", None),
            "excel": result.get("excel") if result else None,
            "pdf": result.get("pdf") if result else None,
            "tracking_id": error_id,
            "status": "failed",
                "extracted_data": {
                    "product_details": safe_pd,
                    "components": safe_components,
                    "product_variants_details": variants_output.get(
                        "product_variants_details",
                        {"variants": variants_output.get("variants", []), "attributes": []}
                    )
                },
            "reason_of_failure": {
                "type": e.__class__.__name__,
                "message": str(e),
                "stage": current_stage,
                "traceback": traceback.format_exc(),
            },
        }
        try:
            if getattr(request_data, "webhook_url", None):
                fwd_headers = build_webhook_headers_from_request(request)
                await send_webhook_async(payload=make_json_safe(webhook_payload), headers=fwd_headers, url=request_data.webhook_url)
        except Exception:
            logging.exception("Domain webhook (failure) failed.")

        return webhook_payload
