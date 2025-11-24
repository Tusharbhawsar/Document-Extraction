from main_utils import get_facility_module, parse_address_data
import logging

logger = logging.getLogger(__name__)

# Global cache for normalized admin supplier names (UPDATED: No longer using facility table)

_fuzzy_cache = {
    "normalized_supplier_names": None,
    "supplier_names": None,
    "admin_suppliers_df": None,
    "admin_supplier_data": None
}

def fuzzy_supplier_match_cached(supplier_names):
    """
    Batch fuzzy match for a list of supplier names using cached admin suppliers table.
    Returns supplier information in the expected format with facility data included.
    UPDATED: Now uses admin suppliers instead of facility table.
    """
    global _fuzzy_cache
    facility = get_facility_module()
    
    # Use cached admin supplier data if available
    if _fuzzy_cache["admin_suppliers_df"] is None:
        _fuzzy_cache["admin_suppliers_df"] = facility.get_all_db_supplier_names()
        _fuzzy_cache["admin_supplier_data"] = facility._db_supplier_cache.get('supplier_data', {})
        
        if _fuzzy_cache["admin_suppliers_df"] and _fuzzy_cache["admin_supplier_data"]:
            _fuzzy_cache["supplier_names"] = _fuzzy_cache["admin_suppliers_df"]
            _fuzzy_cache["normalized_supplier_names"] = [facility.normalize_string(name) for name in _fuzzy_cache["supplier_names"]]
    
    admin_suppliers_df = _fuzzy_cache["admin_suppliers_df"]
    supplier_names_list = _fuzzy_cache["supplier_names"]
    normalized_supplier_names = _fuzzy_cache["normalized_supplier_names"]
    admin_supplier_data = _fuzzy_cache["admin_supplier_data"]
    
    if not admin_suppliers_df or not supplier_names_list or not admin_supplier_data:
        return [None for _ in supplier_names]
    
    results = []
    all_supplier_ids = set()
    
    # First pass: collect all supplier IDs that will be matched
    for supplier_name in supplier_names:
        if not supplier_name or not supplier_name.strip():
            results.append(None)
            continue
            
        normalized_target = facility.normalize_string(supplier_name)
        try:
            from rapidfuzz import process
            
            matches = process.extract(normalized_target, normalized_supplier_names, limit=1)
            
            if matches:
                matched_normalized_name, similarity_score, match_index = matches[0]
                original_matched_name = supplier_names_list[match_index]
                
                # Find the corresponding supplier data from admin suppliers
                matched_supplier_data = None
                supplier_id = None
                for sid, sdata in admin_supplier_data.items():
                    if sdata.get('name', '').lower().strip() == original_matched_name.lower().strip():
                        matched_supplier_data = sdata
                        supplier_id = sid
                        all_supplier_ids.add(supplier_id)
                        break
        except Exception:
            pass
    
    # Batch fetch facility data for all matched suppliers
    facility_details_map = {}
    if all_supplier_ids:
        try:
            # Convert to list for batch fetch
            supplier_ids_list = list(all_supplier_ids)
            # Use asyncio to run the async function
            import asyncio
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                facility_data_batch = loop.run_until_complete(facility.get_facility_data_batch(supplier_ids_list))
                if facility_data_batch:
                    for supplier_id in supplier_ids_list:
                        if supplier_id in facility_data_batch:
                            supplier_facilities = facility_data_batch[supplier_id]
                            facility_details = []
                            if supplier_facilities:
                                for facility_item in supplier_facilities:
                                    facility_details.append({
                                        "facility_id": str(facility_item.get("id", "")),
                                        "facility_name": facility_item.get("name", ""),
                                        "address": facility.parse_address_data(facility_item),
                                        "process": facility_item.get("process", ""),
                                        "active": facility_item.get("active", True),
                                        "verify_status": facility_item.get("verify_status", "")
                                    })
                            facility_details_map[supplier_id] = facility_details
            finally:
                loop.close()
        except Exception as e:
            logger.warning(f"Error fetching facility data for suppliers {list(all_supplier_ids)}: {e}")
    
    # Second pass: build results with facility data
    for supplier_name in supplier_names:
        if not supplier_name or not supplier_name.strip():
            results.append(None)
            continue
            
        normalized_target = facility.normalize_string(supplier_name)
        try:
            from rapidfuzz import process
            
            matches = process.extract(normalized_target, normalized_supplier_names, limit=1)
            
            if matches:
                matched_normalized_name, similarity_score, match_index = matches[0]
                original_matched_name = supplier_names_list[match_index]
                
                # Find the corresponding supplier data from admin suppliers
                matched_supplier_data = None
                supplier_id = None
                for sid, sdata in admin_supplier_data.items():
                    if sdata.get('name', '').lower().strip() == original_matched_name.lower().strip():
                        matched_supplier_data = sdata
                        supplier_id = sid
                        break
                
                # Get facility details for this supplier
                facility_details = facility_details_map.get(supplier_id, [])
                
                # IMPORTANT: RapidFuzz returns scores in 0-100 scale, normalize to 0-1
                normalized_similarity_score = float(similarity_score) / 100.0
                
                # Return supplier information in expected format
                match = {
                    'name': original_matched_name,
                    'id': supplier_id,
                    'similarity_score': normalized_similarity_score,  # Now in 0-1 scale
                    'match_score': normalized_similarity_score,  # Also add match_score
                    'supplier_data': matched_supplier_data,
                    'facility_details': facility_details
                }
            else:
                # No match found, return default supplier info
                match = {
                    'name': supplier_name,
                    'id': None,
                    'similarity_score': 0.0,
                    'match_score': 0.0,
                    'supplier_data': None,
                    'facility_details': []
                }
        except Exception:
            # Error occurred, return default supplier info
            match = {
                'name': supplier_name,
                'id': None,
                'similarity_score': 0.0,
                'match_score': 0.0,
                'supplier_data': None,
                'facility_details': []
            }
        results.append(match)
    return results

async def fuzzy_supplier_match(supplier_name):
    """
    UPDATED: Now uses admin suppliers instead of facility table for fuzzy matching.
    Returns top 3 matches with facility data included.
    """
    facility = get_facility_module()
    
    # Get admin suppliers data
    admin_suppliers_df = facility.get_all_db_supplier_names()
    if not admin_suppliers_df:
        return {
            "extracted": {"supplier_name": supplier_name},
            "matched_with": [],
            "match_status": {"match_percentage": "0", "match_status": "No Match Found"},
            "comments": "No admin suppliers data available"
        }
    
    # Get full admin supplier data
    admin_supplier_data = facility._db_supplier_cache.get('supplier_data', {})
    
    # Try exact match first
    supplier_name_lower = supplier_name.lower().strip()
    for supplier_id, supplier_data in admin_supplier_data.items():
        if supplier_data.get('name', '').lower().strip() == supplier_name_lower:
            # Exact match found - fetch facility data
            facility_details = []
            try:
                facility_data_batch = await facility.get_facility_data_batch([supplier_id])
                if facility_data_batch and supplier_id in facility_data_batch:
                    supplier_facilities = facility_data_batch[supplier_id]
                    if supplier_facilities:
                        for facility_item in supplier_facilities:
                            facility_details.append({
                                "facility_id": str(facility_item.get("id", "")),
                                "facility_name": facility_item.get("name", ""),
                                "address": facility.parse_address_data(facility_item),
                                "process": facility_item.get("process", ""),
                                "active": facility_item.get("active", True),
                                "verify_status": facility_item.get("verify_status", "")
                            })
            except Exception as e:
                logger.warning(f"Error fetching facility data for supplier {supplier_id}: {e}")
            
            return {
                "extracted": {"supplier_name": supplier_name},
                "matched_with": [{
                    "facility_id": str(supplier_data.get("id", "")),
                    "facility_name": supplier_data.get("name", ""),
                    "facility_details": facility_details,
                    "supplier_details": {
                        "supplier_id": str(supplier_id),
                        "supplier_name": supplier_data.get("name", "")
                    },
                    "similarity_score": 1.0,  # Exact match = 100% = 1.0 in 0-1 scale
                    "match_score": 1.0
                }],
                "match_status": {"match_percentage": "100", "match_status": "Client Library"},
                "comments": "Exact match found in admin suppliers"
            }
    
    # Try fuzzy matching
    from rapidfuzz import process
    matches = process.extract(supplier_name, admin_suppliers_df, limit=3)
    
    matched_with = []
    supplier_ids_to_fetch = []
    
    # Collect supplier IDs for facility data fetching
    for match, score, index in matches:
        if score >= 50:  # Reduced threshold from 70 to 50 for better matching
            matched_supplier_name = admin_suppliers_df[index]
            # Find corresponding supplier data
            for supplier_id, supplier_data in admin_supplier_data.items():
                if supplier_data.get('name', '').lower().strip() == matched_supplier_name.lower().strip():
                    supplier_ids_to_fetch.append(supplier_id)
                    # IMPORTANT: RapidFuzz returns scores in 0-100 scale, convert to 0-1 for consistency
                    normalized_score = float(score) / 100.0
                    matched_with.append({
                        "supplier_id": supplier_id,
                        "supplier_name": supplier_data.get("name", ""),
                        "similarity_score": normalized_score,  # Now in 0-1 scale
                        "match_score": normalized_score,  # Also add match_score for consistency
                        "supplier_data": supplier_data
                    })
                    break
    
    # Fetch facility data for all matched suppliers
    facility_details_map = {}
    if supplier_ids_to_fetch:
        try:
            facility_data_batch = await facility.get_facility_data_batch(supplier_ids_to_fetch)
            if facility_data_batch:
                for supplier_id in supplier_ids_to_fetch:
                    if supplier_id in facility_data_batch:
                        supplier_facilities = facility_data_batch[supplier_id]
                        facility_details = []
                        if supplier_facilities:
                            for facility_item in supplier_facilities:
                                facility_details.append({
                                    "facility_id": str(facility_item.get("id", "")),
                                    "facility_name": facility_item.get("name", ""),
                                    "address": facility.parse_address_data(facility_item),
                                    "process": facility_item.get("process", ""),
                                    "active": facility_item.get("active", True),
                                    "verify_status": facility_item.get("verify_status", "")
                                })
                        facility_details_map[supplier_id] = facility_details
        except Exception as e:
            logger.warning(f"Error fetching facility data for suppliers {supplier_ids_to_fetch}: {e}")
    
    # Build final matched_with with facility data
    final_matched_with = []
    for match in matched_with:
        supplier_id = match["supplier_id"]
        facility_details = facility_details_map.get(supplier_id, [])
        
        # Get normalized score (0-1 scale)
        normalized_similarity_score = match["similarity_score"]  # Already in 0-1 scale
        
        final_matched_with.append({
            "facility_id": str(match["supplier_data"].get("id", "")),
            "facility_name": match["supplier_data"].get("name", ""),
            "facility_details": facility_details,
            "supplier_details": {
                "supplier_id": str(supplier_id),
                "supplier_name": match["supplier_data"].get("name", "")
            },
            "similarity_score": normalized_similarity_score,
            "match_score": normalized_similarity_score  # Also add match_score
        })
    
    if final_matched_with:
        # Get best score (already in 0-1 scale)
        best_score = max(match["similarity_score"] for match in final_matched_with)
        # Convert to percentage (0-100) for match_percentage field
        match_percentage = str(int(round(best_score * 100)))
        return {
            "extracted": {"supplier_name": supplier_name},
            "matched_with": final_matched_with,
            "match_status": {"match_percentage": match_percentage, "match_status": "GREENSTORY_LIBRARY"},
            "comments": f"Found {len(final_matched_with)} matches in admin suppliers"
        }
    else:
        return {
            "extracted": {"supplier_name": supplier_name},
            "matched_with": [],
            "match_status": {"match_percentage": "0", "match_status": "No Match Found"},
            "comments": "No matches found in admin suppliers"
        }


async def fuzzy_supplier_match_from_component(component):
    """
    Perform fuzzy matching for supplier based on component information.
    UPDATED: Now uses admin suppliers instead of facility table.
    Returns a list of matched suppliers with similarity scores and facility data.
    """
    facility = get_facility_module()
    
    # Extract supplier name from component
    supplier_name = (
        component.get("component_supplier") or 
        component.get("Component_supplier") or 
        component.get("supplier_name") or 
        ""
    )
    
    if not supplier_name or not supplier_name.strip():
        return []
    
    # Get admin suppliers data
    admin_suppliers_df = facility.get_all_db_supplier_names()
    if not admin_suppliers_df:
        return []
    
    # Get full admin supplier data
    admin_supplier_data = facility._db_supplier_cache.get('supplier_data', {})
    
    # Try exact match first
    supplier_name_lower = supplier_name.lower().strip()
    for supplier_id, supplier_data in admin_supplier_data.items():
        if supplier_data.get('name', '').lower().strip() == supplier_name_lower:
            # Exact match found - fetch facility data
            facility_details = []
            try:
                facility_data_batch = await facility.get_facility_data_batch([supplier_id])
                if facility_data_batch and supplier_id in facility_data_batch:
                    supplier_facilities = facility_data_batch[supplier_id]
                    if supplier_facilities:
                        for facility_item in supplier_facilities:
                            facility_details.append({
                                "facility_id": str(facility_item.get("id", "")),
                                "facility_name": facility_item.get("name", ""),
                                "address": facility.parse_address_data(facility_item),
                                "process": facility_item.get("process", ""),
                                "active": facility_item.get("active", True),
                                "verify_status": facility_item.get("verify_status", "")
                            })
            except Exception as e:
                logger.warning(f"Error fetching facility data for supplier {supplier_id}: {e}")
            
            return [{
                "facility_id": str(supplier_data.get("id", "")),
                "facility_name": supplier_data.get("name", ""),
                "facility_details": facility_details,
                "supplier_details": {
                    "supplier_id": str(supplier_id),
                    "supplier_name": supplier_data.get("name", "")
                },
                "similarity_score": 1.0,  # Exact match = 100% = 1.0 in 0-1 scale
                "match_score": 1.0
            }]
    
    # Try fuzzy matching
    from rapidfuzz import process
    matches = process.extract(supplier_name, admin_suppliers_df, limit=3)
    
    results = []
    supplier_ids_to_fetch = []
    
    # Collect supplier IDs for facility data fetching
    for match, score, index in matches:
        if score >= 50:  # Reduced threshold from 70 to 50 for better matching
            matched_supplier_name = admin_suppliers_df[index]
            # Find corresponding supplier data
            for supplier_id, supplier_data in admin_supplier_data.items():
                if supplier_data.get('name', '').lower().strip() == matched_supplier_name.lower().strip():
                    supplier_ids_to_fetch.append(supplier_id)
                    # IMPORTANT: RapidFuzz returns scores in 0-100 scale, convert to 0-1 for consistency
                    normalized_score = float(score) / 100.0
                    results.append({
                        "supplier_id": supplier_id,
                        "supplier_name": supplier_data.get("name", ""),
                        "similarity_score": normalized_score,  # Now in 0-1 scale
                        "match_score": normalized_score,  # Also add match_score for consistency
                        "supplier_data": supplier_data
                    })
                    break
    
    # Fetch facility data for all matched suppliers
    facility_details_map = {}
    if supplier_ids_to_fetch:
        try:
            facility_data_batch = await facility.get_facility_data_batch(supplier_ids_to_fetch)
            if facility_data_batch:
                for supplier_id in supplier_ids_to_fetch:
                    if supplier_id in facility_data_batch:
                        supplier_facilities = facility_data_batch[supplier_id]
                        facility_details = []
                        if supplier_facilities:
                            for facility_item in supplier_facilities:
                                facility_details.append({
                                    "facility_id": str(facility_item.get("id", "")),
                                    "facility_name": facility_item.get("name", ""),
                                    "address": facility.parse_address_data(facility_item),
                                    "process": facility_item.get("process", ""),
                                    "active": facility_item.get("active", True),
                                    "verify_status": facility_item.get("verify_status", "")
                                })
                        facility_details_map[supplier_id] = facility_details
        except Exception as e:
            logger.warning(f"Error fetching facility data for suppliers {supplier_ids_to_fetch}: {e}")
    
    # Build final results with facility data
    final_results = []
    for result in results:
        supplier_id = result["supplier_id"]
        facility_details = facility_details_map.get(supplier_id, [])
        
        # Get normalized score (already in 0-1 scale)
        normalized_similarity_score = result["similarity_score"]
        
        final_results.append({
            "facility_id": str(result["supplier_data"].get("id", "")),
            "facility_name": result["supplier_data"].get("name", ""),
            "facility_details": facility_details,
            "supplier_details": {
                "supplier_id": str(supplier_id),
                "supplier_name": result["supplier_data"].get("name", "")
            },
            "similarity_score": normalized_similarity_score,
            "match_score": normalized_similarity_score  # Also add match_score
        })
    
    return final_results
