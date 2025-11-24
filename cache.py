import threading
from logger import setup_logger

logger = setup_logger("cache_module")

# Shared cache for facilities and suppliers
_facility_cache = {
    "facilities_df": None,
    "supplier_dict": {},
    "cache_initialized": False,  # Flag to prevent multiple initializations
    "lock": threading.Lock()  # Thread safety
}

def initialize_cache():
    with _facility_cache["lock"]:
        if _facility_cache["cache_initialized"]:
            logger.info("Cache already initialized, skipping initialization.")
            return
        try:
            # Cache initialization code here
            # e.g., load dataframes, populate supplier_dict, etc.
            logger.info("Starting cache initialization.")
            
            # Example placeholder for real initialization:
            # _facility_cache["facilities_df"] = load_facilities_dataframe()
            # _facility_cache["supplier_dict"] = load_supplier_data()

            _facility_cache["cache_initialized"] = True
            logger.info("Cache initialized successfully.")
        except Exception as e:
            logger.error(f"Error during cache initialization: {e}", exc_info=True)
            raise
