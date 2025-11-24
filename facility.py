import pandas as pd
import re
import asyncio
import os
from sqlalchemy import create_engine, text, Table, Column, Integer, String, Boolean, DateTime, MetaData, select, bindparam
from sqlalchemy.exc import SQLAlchemyError
from rapidfuzz import process, fuzz
import logging
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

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

# When True, force flow to use GreenStory admin data only and avoid
# performing client DB queries/fetches. This mode is used when converting
# the matching flow to GS-only for testing/validation.
GS_ONLY_MODE = False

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

# SQLAlchemy metadata and table definitions
metadata = MetaData(schema="suppliers")

# Define supplier table for SQLAlchemy ORM/Core usage
supplier_table = Table(
    'supplier', metadata,
    Column('id', Integer, primary_key=True),
    Column('name', String),
    Column('type_ids', String),
    Column('county_code', String),
    Column('phone_number', String),
    Column('email', String),
    Column('industry', String),
    Column('website', String),
    Column('description', String),
    Column('address', String),  # JSON stored as string
    Column('verify_status', String),
    Column('adding_status', String),
    Column('gs_supplier_id', String),
    Column('audited', Boolean),
    Column('active', Boolean),
    Column('is_duplicate', Boolean),
    Column('is_public', Boolean),
    Column('edit_by', String),
    Column('added_by', String),
    Column('brand_id', Integer),
    Column('created_at', DateTime),
    Column('modified_at', DateTime),
    schema="suppliers"
)

# Define facility table for SQLAlchemy ORM/Core usage
facility_table = Table(
    'facility', metadata,
    Column('id', Integer, primary_key=True),
    Column('created_at', DateTime),
    Column('modified_at', DateTime),
    Column('name', String),
    Column('type_id', Integer),
    Column('process', String),  # JSON stored as string
    Column('address', String),  # JSON stored as string
    Column('sustainability_source', String),
    Column('active', Boolean),
    Column('supplier_id', Integer),
    Column('verify_status', String),
    schema="suppliers"
)

import threading
import threading
# Import the shared cache from cache.py
from cache import _facility_cache
_db_supplier_cache = {
    'names': None,
    'supplier_data': None,
    'lock': threading.Lock()
}

def get_all_db_supplier_names():
    """
    Fetch and cache all supplier names from the GreenStory DB (suppliers.supplier table).
    Only fetches suppliers added by 'admin' for better quality data.
    Returns:
        list: List of supplier names (lowercased, deduplicated)
    """
    if _db_supplier_cache['names'] is not None:
        return _db_supplier_cache['names']
    with _db_supplier_cache['lock']:
        if _db_supplier_cache['names'] is not None:
            return _db_supplier_cache['names']
        engine = get_database_connection()
        if engine is None:
            logger.error("Failed to get database connection for supplier names")
            return []
        try:
            # Use SQLAlchemy Core constructs for admin supplier query
            stmt = select(
                supplier_table.c.id,
                supplier_table.c.name,
                supplier_table.c.added_by
            ).where(supplier_table.c.added_by == 'admin')
            
            logger.info(f"Executing query for admin-added suppliers using SQLAlchemy")
            with engine.connect() as conn:
                result = conn.execute(stmt)
                df = pd.DataFrame(result.fetchall(), columns=result.keys())

            if df.empty:
                logger.warning("No admin-added suppliers found in database")
                _db_supplier_cache['names'] = []
                return []

            # Extract names and create supplier ID mapping for better performance
            names = df['name'].dropna().astype(str).str.lower().unique().tolist()
            _db_supplier_cache['names'] = names

            # Also cache the full supplier data for quick lookups
            supplier_dict = {}
            for _, row in df.iterrows():
                supplier_id = str(row.get('id', ''))
                if supplier_id:
                    supplier_dict[supplier_id] = dict(row)

            _db_supplier_cache['supplier_data'] = supplier_dict
            logger.info(f"Fetched {len(names)} unique supplier names from {len(supplier_dict)} admin-added suppliers")
            return names
        except Exception as e:
            logger.error(f"Error fetching supplier names from DB: {e}")
            return []

def get_supplier_data_by_id(supplier_id):
    """
    Get supplier data by ID from cache (admin-added suppliers only).
    Args:
        supplier_id (str): The supplier ID to look up
    Returns:
        dict: Supplier data or None if not found
    """
    if not supplier_id:
        return None

    # Ensure cache is populated
    get_all_db_supplier_names()

    with _db_supplier_cache['lock']:
        supplier_data = _db_supplier_cache.get('supplier_data', {})
        return supplier_data.get(str(supplier_id))

def get_supplier_id_by_name(supplier_name):
    """
    Get supplier ID by name from cache (admin-added suppliers only).
    Args:
        supplier_name (str): The supplier name to look up
    Returns:
        str: Supplier ID or None if not found
    """
    if not supplier_name:
        return None

    # Ensure cache is populated
    get_all_db_supplier_names()

    with _db_supplier_cache['lock']:
        supplier_data = _db_supplier_cache.get('supplier_data', {})
        supplier_name_lower = supplier_name.lower().strip()
        
        # Search through supplier data to find matching name
        for supplier_id, data in supplier_data.items():
            if data.get('name', '').lower().strip() == supplier_name_lower:
                return supplier_id
        
        return None



def get_database_connection():
    """
    Create and return a SQLAlchemy engine using environment variables.
    """

    db_host = os.getenv('DB_HOST')
    db_name = os.getenv('DB_NAME')
    db_user = os.getenv('DB_USER')
    db_password = os.getenv('DB_PASSWORD')
    db_schema = os.getenv('DB_SCHEMA', 'public')
    if not all([db_host, db_name, db_user, db_password]):
        return None
    url = f"postgresql+psycopg2://{db_user}:{db_password}@{db_host}/{db_name}"
    try:
        # Include suppliers schema in search path for table access
        engine = create_engine(url, connect_args={"options": f"-csearch_path={db_schema},suppliers"})
        return engine
    except Exception as e:
        print(f"Error creating DB engine: {e}")
        return None

def create_default_matched_structure(entity_type):
    """
    Returns a default matched structure for the given entity type.
    Now returns an array with a single default structure for backward compatibility.
    """
    if entity_type == "facility":
        return [{
            "facility_id": "",
            "facility_name": "",
            "address": {"geo_code": ""},
            "supplier_details": {"supplier_id": "", "supplier_name": ""}
        }]
    return []

def calculate_match_status(similarity_score):
    """
    Returns a match status string based on similarity score.
    """
    try:
        score = float(similarity_score)
    except Exception:
        return "No Match"
    if score >= 90:
        return "Greenstory Library"
    elif score >= 70:
        return "Partial Match"
    else:
        return "No Match"


# Global cache for facilities DataFrame (now shared with main_utils)
# _facilities_cache removed, using _facility_cache from main_utils

def get_facilities_data():
    """
    DEPRECATED: This function queries the suppliers.facility table which is no longer used.
    All supplier matching now goes through admin suppliers table (suppliers.supplier where added_by = 'admin').
    This function is kept for backward compatibility but should not be used.
    Use get_all_db_supplier_names() and admin supplier data instead.
    Returns:
        pd.DataFrame: DataFrame containing all facility data (DEPRECATED)
    """
    logger.warning("DEPRECATED: get_facilities_data() is deprecated. Use admin suppliers instead.")
    return None

def normalize_string(text):
    """
    Enhanced string normalization for better fuzzy matching.

    Args:
        text (str): Text to normalize

    Returns:
        str: Normalized text
    """
    if not text or pd.isna(text):
        return ""

    # Convert to string and lowercase
    text = str(text).lower().strip()

    # Remove extra whitespace
    text = re.sub(r'\s+', ' ', text)

    # Remove common business suffixes and prefixes (expanded list)
    business_terms = [
        r'\b(pvt\.?\s*ltd\.?|private\s*limited|p\.?\s*ltd\.?|pvt\s+ltd)\b',
        r'\b(ltd\.?|limited|ltd|limitee)\b',
        r'\b(inc\.?|incorporated|inc|corp\.?|corporation|corp)\b',
        r'\b(co\.?|company|co|llc|llp|llc\.?|llp\.?)\b',
        r'\b(mills?|textiles?|industries?|enterprises?|group)\b',
        r'\b(international|int\'l|global|worldwide)\b',
        r'\b(india|indian|indian\s+subcontinent)\b',
        r'\b(and|&|n|\+|\s+and\s+)\b',
        r'\b(the|a|an)\b',
        r'\b(ltd\.?\s*co\.?|co\.?\s*ltd\.?)\b',
        r'\b(private|public|joint\s*stock)\b'
    ]

    for term in business_terms:
        text = re.sub(term, '', text, flags=re.IGNORECASE)

    # Remove special characters but keep spaces, dots, and hyphens
    text = re.sub(r'[^\w\s.-]', '', text)

    # Remove multiple consecutive dots or hyphens
    text = re.sub(r'[.-]{2,}', '', text)

    # Clean up extra spaces again
    text = re.sub(r'\s+', ' ', text).strip()

    # Remove leading/trailing dots and hyphens
    text = text.strip('.-')

    return text

def find_most_similar_facility(target_name="Agrasen"):
    """
    DEPRECATED: This function uses facility table matching which is no longer used.
    All supplier matching now goes through admin suppliers table.
    Use fuzzy_supplier_match() from fuzzy_functions.py instead.
    
    Find the facility with name most similar to the target name using fuzzy matching.

    Args:
        target_name (str): The name to search for
    Returns:
        dict: Dictionary containing the best match facility data and similarity score
    """
    logger.warning("DEPRECATED: find_most_similar_facility() is deprecated. Use admin suppliers matching instead.")
    return None

def find_most_similar_facilities(target_names):
    """
    DEPRECATED: This function uses facility table matching which is no longer used.
    All supplier matching now goes through admin suppliers table.
    Use fuzzy_supplier_match_cached() from fuzzy_functions.py instead.
    
    Enhanced fuzzy matching with multiple scoring methods and better thresholds.
    Processes all targets in batch for efficiency and returns top 3 matches.

    Args:
        target_names (list): List of names to search for
    Returns:
        dict: Dictionary mapping target_name to list of top 3 result dicts
    """
    logger.warning("DEPRECATED: find_most_similar_facilities() is deprecated. Use admin suppliers matching instead.")
    return {name: [] for name in target_names}




async def get_supplier_data(supplier_id):
    """
    Asynchronously query supplier data from suppliers.supplier table by supplier_id.
    For direct supplier ID lookups, no admin restriction is applied.
    Args:
        supplier_id (str): The supplier ID to search for
    Returns:
        dict: Dictionary containing supplier data or None if not found
    """
    logger.info(f"Querying supplier data for supplier_id: {supplier_id}")
    if not supplier_id:
        logger.warning("No supplier_id provided")
        return None

    # First try to get from cache (admin-added suppliers only)
    cached_data = get_supplier_data_by_id(supplier_id)
    if cached_data:
        logger.info(f"Found supplier data in cache for ID: {supplier_id}")
        return cached_data
    # If GS-only mode is enabled, do NOT perform client DB queries. Return
    # None here to indicate no direct-sourced client supplier data is available.
    if GS_ONLY_MODE:
        logger.info(f"GS_ONLY_MODE enabled: skipping DB fetch for supplier_id={supplier_id}")
        return None

    # Fall back to database query for direct supplier ID lookup (no admin restriction)
    loop = asyncio.get_event_loop()
    def _fetch():
        engine = get_database_connection()
        if engine is None:
            logger.error("Failed to get database connection")
            return None
        try:
            # Use SQLAlchemy Core constructs for single supplier lookup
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
                supplier_table.c.added_by,
                supplier_table.c.brand_id,
                supplier_table.c.created_at,
                supplier_table.c.modified_at,
            ).where(supplier_table.c.id == bindparam("supplier_id"))
            
            logger.info(f"Executing SQLAlchemy supplier ID query for supplier_id: {supplier_id}")
            with engine.connect() as conn:
                result = conn.execute(stmt, {"supplier_id": supplier_id})
                row = result.fetchone()
                if row:
                    supplier_data = dict(row._mapping)
                    # Parse address data
                    supplier_data['address'] = parse_address_data(supplier_data)
                    logger.info(f"Successfully retrieved supplier data from DB for ID: {supplier_id}")
                    return supplier_data
                else:
                    logger.warning(f"No supplier found with ID: {supplier_id}")
                    return None
        except SQLAlchemyError as e:
            logger.error(f"Database error while querying supplier: {e}")
            print(f"Database error: {e}")
            return None
        except Exception as e:
            logger.error(f"Unexpected error while querying supplier: {e}")
            print(f"Error: {e}")
            return None
    with ThreadPoolExecutor() as executor:
        return await loop.run_in_executor(executor, _fetch)


async def get_supplier_data_batch(supplier_ids):
    """
    Batch query supplier data from suppliers.supplier table by multiple supplier_ids.
    For direct supplier ID lookups, no admin restriction is applied.
    Args:
        supplier_ids (list): List of supplier IDs to search for
    Returns:
        dict: Dictionary mapping supplier_id to supplier data or None if not found
    """
    if not supplier_ids:
        return {}

    logger.info(f"Batch querying supplier data for {len(supplier_ids)} supplier IDs")

    # If GS-only mode is enabled, do NOT perform client DB queries. Instead
    # return only any cache hits we have for admin-added suppliers.
    if GS_ONLY_MODE:
        logger.info("GS_ONLY_MODE enabled: returning cached admin supplier data only (no DB batch query)")
        results = {}
        for sid in supplier_ids:
            if not sid:
                continue
            cached = get_supplier_data_by_id(sid)
            if cached:
                results[str(sid).strip()] = cached
        logger.info(f"GS_ONLY_MODE: returning {len(results)} cached suppliers out of {len(supplier_ids)} requested")
        return results

    results = {}
    # For direct supplier ID lookups from client library matches, prioritize DB query over cache
    # Only check cache for admin suppliers, but always do DB query for all IDs
    loop = asyncio.get_event_loop()
    def _batch_fetch():
        engine = get_database_connection()
        if engine is None:
            logger.error("Failed to get database connection")
            return {}

        try:
            # Use SQLAlchemy Core constructs for better type safety and JSON handling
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
                supplier_table.c.added_by,
                supplier_table.c.brand_id,
                supplier_table.c.created_at,
                supplier_table.c.modified_at,
            ).where(supplier_table.c.id.in_(bindparam("supplier_ids", expanding=True)))

            logger.info(f"Executing SQLAlchemy batch query with explicit field selection for {len(supplier_ids)} supplier IDs")
            logger.debug(f"Database connection status: {engine is not None}")
            logger.debug(f"Query parameters: supplier_ids={supplier_ids[:5]}...")  # Log first 5 IDs

            with engine.connect() as conn:
                # Execute the SQLAlchemy statement with proper parameter binding
                result = conn.execute(stmt, {"supplier_ids": supplier_ids})
                rows = result.fetchall()

                batch_results = {}
                for row in rows:
                    supplier_data = dict(row._mapping)
                    supplier_id = str(supplier_data.get('id', ''))
                    if supplier_id:
                        # Parse address data
                        supplier_data['address'] = parse_address_data(supplier_data)
                        batch_results[supplier_id] = supplier_data
                        # DEBUG: Log what fields we actually got
                        logger.debug(f"Supplier {supplier_id} fields: {list(supplier_data.keys())}")
                        # DEBUG: Log address parsing
                        raw_address = row._mapping.get('address', '')
                        if isinstance(raw_address, str):
                            try:
                                import json
                                parsed_address = json.loads(raw_address)
                                logger.debug(f"Supplier {supplier_id} address parsed: {parsed_address}")
                            except:
                                logger.debug(f"Supplier {supplier_id} address not JSON: {raw_address[:100]}...")
                        else:
                            logger.debug(f"Supplier {supplier_id} address type: {type(raw_address)}")

                logger.info(f"Retrieved {len(batch_results)} suppliers with complete field data")
                logger.info(f"Sample supplier data keys: {list(batch_results.values())[0].keys() if batch_results else 'No data'}")
                return batch_results

        except SQLAlchemyError as e:
            logger.error(f"Database error in batch query: {e}")
            return {}
        except Exception as e:
            logger.error(f"Unexpected error in batch query: {e}")
            return {}

    # Always do direct DB query for supplier_ids from client library matches
    batch_results = await loop.run_in_executor(None, _batch_fetch)
    results.update(batch_results)

    # Also check cache for any additional admin supplier data that might be available
    for supplier_id in supplier_ids:
        if supplier_id and supplier_id not in results:
            cached_data = get_supplier_data_by_id(supplier_id)
            if cached_data:
                results[supplier_id] = cached_data
                logger.debug(f"Found additional supplier data in cache for ID: {supplier_id}")

    logger.info(f"Total supplier data retrieved: {len(results)} out of {len(supplier_ids)} requested")
    return results


async def get_facility_data_batch(supplier_ids):
    """
    Batch query facility data from suppliers.facility table by multiple supplier_ids.
    Args:
        supplier_ids (list): List of supplier IDs to search for
    Returns:
        dict: Dictionary mapping supplier_id to list of facility data
    """
    if not supplier_ids:
        return {}

    logger.info(f"Batch querying facility data for {len(supplier_ids)} supplier IDs")
    results = {}

    loop = asyncio.get_event_loop()
    def _batch_fetch():
        engine = get_database_connection()
        if engine is None:
            logger.error("Failed to get database connection")
            return {}

        try:
            # Defensive normalization of supplier_ids: strip and coerce numeric strings to ints
            normalized_ids = [str(x).strip() for x in supplier_ids if x is not None]
            coerced_params = [int(x) if x.isdigit() else x for x in normalized_ids]

            # Use SQLAlchemy Core constructs for facility table query
            stmt = select(
                facility_table.c.id,
                facility_table.c.created_at,
                facility_table.c.modified_at,
                facility_table.c.name,
                facility_table.c.type_id,
                facility_table.c.process,
                facility_table.c.address,
                facility_table.c.sustainability_source,
                facility_table.c.active,
                facility_table.c.supplier_id,
                facility_table.c.verify_status,
            ).where(facility_table.c.supplier_id.in_(bindparam("supplier_ids", expanding=True)))

            logger.info(f"Executing SQLAlchemy batch query for facilities with {len(normalized_ids)} supplier IDs (sample: {normalized_ids[:5]})")
            # Log detailed debug info about parameter types to diagnose empty-result issues
            try:
                param_types = [(type(x).__name__, x) for x in coerced_params[:10]]
                logger.debug(f"Facility query parameters types/sample: {param_types}")
            except Exception:
                logger.debug("Could not log param type/sample for facility query")

            with engine.connect() as conn:
                # Primary attempt: use coerced_params (ints where possible)
                params = {"supplier_ids": coerced_params}
                result = conn.execute(stmt, params)
                rows = result.fetchall()

                # If no rows returned and we had mixed types, try again using strictly int-only list
                if not rows:
                    try:
                        int_ids = [int(x) for x in normalized_ids if x.isdigit()]
                        logger.debug(f"First attempt returned 0 rows; int_ids candidate for retry: {int_ids[:10]}")
                        if int_ids and int_ids != coerced_params:
                            logger.info(f"No rows returned on first attempt, retrying facility query with int IDs: {int_ids[:5]}")
                            result = conn.execute(stmt, {"supplier_ids": int_ids})
                            rows = result.fetchall()
                            logger.debug(f"Retry with int_ids returned {len(rows)} rows")
                    except Exception:
                        # Ignore conversion issues and continue
                        pass

                batch_results = {}
                for row in rows:
                    facility_data = dict(row._mapping)
                    supplier_id = str(facility_data.get('supplier_id', '')).strip()
                    if supplier_id:
                        # Parse address and process data if they are JSON strings
                        facility_data['address'] = parse_address_data(facility_data)
                        facility_data['process'] = parse_process_data(facility_data.get('process', ''))

                        if supplier_id not in batch_results:
                            batch_results[supplier_id] = []
                        batch_results[supplier_id].append(facility_data)

                logger.info(f"Retrieved facility data for {len(batch_results)} suppliers")
                return batch_results

        except SQLAlchemyError as e:
            logger.error(f"Database error in facility batch query: {e}")
            return {}
        except Exception as e:
            logger.error(f"Unexpected error in facility batch query: {e}")
            return {}

    batch_results = await loop.run_in_executor(None, _batch_fetch)
    results.update(batch_results)

    logger.info(f"Total facility data retrieved for {len(results)} suppliers out of {len(supplier_ids)} requested")
    return results


async def get_supplier_data_batch_with_company_filter(supplier_ids, company_id=None):
    """
    Batch query supplier data from suppliers.supplier table by multiple supplier_ids,
    filtered by company_id to prevent cross-company matches.
    Args:
        supplier_ids (list): List of supplier IDs to search for
        company_id (str): Company ID to filter suppliers by (prevents cross-company access)
    Returns:
        dict: Dictionary mapping supplier_id to supplier data or None if not found
    """
    if not supplier_ids:
        return {}

    logger.info(f"Batch querying supplier data for {len(supplier_ids)} supplier IDs with company filter: {company_id}")

    # GS-only mode: avoid client DB queries; return cache hits only
    if GS_ONLY_MODE:
        logger.info("GS_ONLY_MODE enabled: returning cached admin supplier data only (no DB query with company filter)")
        results = {}
        for sid in supplier_ids:
            if not sid:
                continue
            cached = get_supplier_data_by_id(sid)
            if cached:
                # Honor company filter by checking brand_id when provided
                if company_id:
                    try:
                        if str(cached.get('brand_id')) != str(company_id):
                            continue
                    except Exception:
                        pass
                results[str(sid).strip()] = cached
        logger.info(f"GS_ONLY_MODE: returning {len(results)} cached suppliers out of {len(supplier_ids)} requested")
        return results

    results = {}
    loop = asyncio.get_event_loop()
    def _batch_fetch():
        engine = get_database_connection()
        if engine is None:
            logger.error("Failed to get database connection")
            return {}

        try:
            # Use SQLAlchemy Core constructs for better type safety and JSON handling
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
                supplier_table.c.added_by,
                supplier_table.c.brand_id,
                supplier_table.c.created_at,
                supplier_table.c.modified_at,
            ).where(supplier_table.c.id.in_(bindparam("supplier_ids", expanding=True)))

            # Initialize params dict FIRST
            params = {"supplier_ids": supplier_ids}

            # Add company filter if provided
            if company_id:
                try:
                    company_id_int = int(company_id)
                    stmt = stmt.where(supplier_table.c.brand_id == bindparam("company_id"))
                    params["company_id"] = company_id_int  # ✅ Now params is defined
                    logger.info(f"Applied company filter: brand_id = {company_id_int}")
                except (ValueError, TypeError) as e:
                    logger.warning(f"Invalid company_id format '{company_id}', skipping company filter: {e}")

            logger.info(f"Executing SQLAlchemy batch query with company filter for {len(supplier_ids)} supplier IDs")

            with engine.connect() as conn:
                result = conn.execute(stmt, params)  # ✅ Use params consistently
                rows = result.fetchall()

                batch_results = {}
                for row in rows:
                    supplier_data = dict(row._mapping)
                    supplier_id = str(supplier_data.get('id', ''))
                    if supplier_id:
                        # Parse address data
                        supplier_data['address'] = parse_address_data(supplier_data)
                        batch_results[supplier_id] = supplier_data

                logger.info(f"Retrieved {len(batch_results)} suppliers with company filter applied")
                return batch_results

        except SQLAlchemyError as e:
            logger.error(f"Database error in company-filtered batch query: {e}")
            return {}
        except Exception as e:
            logger.error(f"Unexpected error in company-filtered batch query: {e}")
            return {}

    # Execute the batch query
    batch_results = await loop.run_in_executor(None, _batch_fetch)
    results.update(batch_results)

    logger.info(f"Total supplier data retrieved with company filter: {len(results)} out of {len(supplier_ids)} requested")
    return results


def parse_process_data(process_data):
    """
    Parse process data from facility data, handling JSON string format.
    Returns a list of process objects or empty list if parsing fails.
    """
    import json

    if not process_data:
        return []

    # Handle case where process is already parsed as list
    if isinstance(process_data, list):
        return process_data

    # Handle case where process is a JSON string
    if isinstance(process_data, str):
        try:
            parsed_process = json.loads(process_data)
            if isinstance(parsed_process, list):
                return parsed_process
        except (json.JSONDecodeError, TypeError) as e:
            logger.warning(f"Failed to parse process JSON: {process_data}, error: {e}")

    return []


async def display_facility_match_result(results):
    """
    Display the fuzzy matching results in terminal.
    Args:
        results (list): List of results from find_most_similar_facility function
    """
    if not results or len(results) == 0:
        print("No matches found.")
        return

    print(f"Found {len(results)} top matches:")
    print("=" * 50)

    for i, result in enumerate(results):
        print(f"\nMatch #{i+1} (Rank: {result.get('rank', i+1)}):")
        print(f"Similarity Score: {result.get('similarity_score', 0)}")
        print(f"Scorer: {result.get('match_scorer', 'Unknown')}")

        facility_data = result['facility_data']
        supplier_id = facility_data.get("supplier_id", "")
        supplier_data = await get_supplier_data(supplier_id) if supplier_id else None
        supplier_name = supplier_data.get('name', '') if supplier_data else ''

        print("facility_details: {")
        print(f'  facility_id: "{facility_data.get("id", "")}"')
        print(f'  facility_name: "{facility_data.get("name", "")}"')
        print("  address: {")
        address = facility_data.get('address', {})
        if isinstance(address, dict):
            geo_code = address.get('geo_code', '')
        else:
            geo_code = ''
        print(f'    geo_code: "{geo_code}"')
        print("  }")
        print("}")
        print()
        print("supplier_details: {")
        print(f'  supplier_id: "{supplier_id}"')
        print(f'  supplier_name: "{supplier_name}"')
        print("}")
        print("-" * 30)




async def get_facility_and_supplier_details(supplier_name: str) -> dict:
    """
    DEPRECATED: This function uses facility table matching which is no longer used.
    All supplier matching now goes through admin suppliers table.
    Use fuzzy_supplier_match() from fuzzy_functions.py instead.
    
    Get facility and supplier details with proper separation of extracted vs matched data (async).
    Now returns top 3 matches in matched_with array.
    Args:
        supplier_name (str): The supplier name to search for (extracted data)
    Returns:
        dict: Dictionary containing facility_details with extracted/matched separation
    """
    logger.warning("DEPRECATED: get_facility_and_supplier_details() is deprecated. Use admin suppliers matching instead.")
    return {
        "extracted": {"supplier_name": supplier_name or ""},
        "matched_with": [],
        "match_status": {"match_percentage": "0", "match_status": "No Match"},
        "comments": "Deprecated function - use admin suppliers matching"
    }
