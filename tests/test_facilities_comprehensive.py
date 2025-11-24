"""
Comprehensive facility tests consolidating all facility-related test cases.
Includes: test_facilities, test_facility_and_variants, test_facility_batch_fetch, 
test_facility_more, test_no_null_facility_details
"""
import asyncio
import copy
import pytest
import os
import json
import logging
from types import SimpleNamespace

from main import (
    enrich_supplier_info_for_components,
    validate_and_fix_missing_facilities,
    ensure_facility_details_populated,
    get_pdf_and_excel,
    run_bom_lookup,
    get_cached_client_suppliers,
    build_webhook_headers_from_request,
    run_enhanced_bom_matching,
    get_facility_details_for_supplier,
    NewBOMRequest
)
from main_utils import get_facility_module

# Use the same FakeFacility from harness by importing harness helper
from tests.test_harness import setup_fake_get_facility_module

import facility

logger = logging.getLogger(__name__)


# ==================== Mock Classes ====================

class MockResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class MockConn:
    def __init__(self, behavior):
        # behavior is a callable that receives params and returns rows
        self.behavior = behavior

    def execute(self, stmt, params=None):
        rows = self.behavior(params or {})
        return MockResult(rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class MockEngine:
    def __init__(self, behavior):
        self.behavior = behavior

    def connect(self):
        return MockConn(self.behavior)


# ==================== Tests from test_facilities.py ====================

@pytest.mark.asyncio
async def test_copy_facilities_from_matched_with_to_selected():
    """Test that facilities are copied from matched_with to selected."""
    setup_fake_get_facility_module()

    components = [
        {'component_supplier': 'Global Supplier', 'extracted': {'Component Name': 'Comp A'}},
    ]

    match_results = [
        {
            'selected': {
                'supplier_id': '100',
                'supplier_name': 'Global Supplier',
                'match_score': 0.9,
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {
                            'supplier_id': '100',
                            'facility_details': []
                        }
                    },
                    'matched_with': []
                }
            },
            'matched_with': [
                {
                    'supplier_id': '200',
                    'supplier_name': 'Wilson Garment',
                    'match_score': 0.6,
                }
            ]
        }
    ]

    enriched = await enrich_supplier_info_for_components(components, match_results, request=None, client_suppliers_full=None)
    validated = await validate_and_fix_missing_facilities(enriched, request=None, client_suppliers_full=None)

    # Expect selected primary for component 0 to have facility_details copied (from supplier 200)
    sel = validated[0]['selected']
    supplier_info = sel.get('supplier_info', {})
    primary_selected = supplier_info.get('primary_supplier', {}).get('selected', {})
    fac = primary_selected.get('facility_details', [])

    assert isinstance(fac, list)
    assert len(fac) > 0, 'Facility details should be populated by copying from matched_with'

    # Since copying now includes supplier_id+facility_details, expect supplier_id updated to matched_with's id
    assert primary_selected.get('supplier_id') == '200'


# ==================== Tests from test_facility_and_variants.py ====================

@pytest.mark.asyncio
async def test_facility_details_fill_integration_or_skip():
    """
    Intensive integration test: fetch ALL supplier ids from DB (via facility module) and ensure 
    facility details are properly fulfilled. Covers edge cases with actual data and DB calls, 
    then summarizes fulfillment status.
    
    This test requires DB environment variables to be set (DB_HOST, DB_NAME, DB_USER, DB_PASSWORD).
    If they are not set, the test will be skipped.
    """
    # Check DB env
    if not all((os.getenv('DB_HOST'), os.getenv('DB_NAME'), os.getenv('DB_USER'), os.getenv('DB_PASSWORD'))):
        pytest.skip('DB env not configured; skipping integration facility tests')

    facility_module = get_facility_module()

    # Get ALL supplier IDs from DB (admin-added suppliers)
    names = facility_module.get_all_db_supplier_names()
    supplier_data = facility_module._db_supplier_cache.get('supplier_data', {})
    all_supplier_ids = list(supplier_data.keys())
    
    assert isinstance(all_supplier_ids, list)
    assert len(all_supplier_ids) > 0, "No supplier IDs found in DB"
    
    logger.info(f"Testing facility fulfillment for {len(all_supplier_ids)} supplier IDs")

    # Fetch facility data for ALL supplier IDs to know ground truth
    facility_map = await facility_module.get_facility_data_batch(all_supplier_ids)
    assert isinstance(facility_map, dict)
    
    # Count suppliers with facilities
    suppliers_with_facilities = {sid for sid, facs in facility_map.items() if facs}
    suppliers_without_facilities = set(all_supplier_ids) - suppliers_with_facilities
    
    logger.info(f"Ground truth: {len(suppliers_with_facilities)} suppliers have facilities, {len(suppliers_without_facilities)} do not")

    # Create enriched_results structure for ALL supplier IDs
    enriched_results = []
    for sid in all_supplier_ids:
        enriched_results.append({
            'selected': {
                'supplier_id': sid,
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {
                            'supplier_id': sid,
                            'facility_details': []  # Start empty
                        }
                    }
                }
            },
            'matched_with': []
        })

    # Call ensure_facility_details_populated to fulfill facility details
    fixed = await ensure_facility_details_populated(enriched_results)
    assert isinstance(fixed, list)
    assert len(fixed) == len(all_supplier_ids)

    # Analyze fulfillment results
    fulfillment_summary = {
        'total_suppliers': len(all_supplier_ids),
        'suppliers_with_facilities_in_db': len(suppliers_with_facilities),
        'suppliers_without_facilities_in_db': len(suppliers_without_facilities),
        'fulfilled_with_facilities': 0,
        'fulfilled_without_facilities': 0,
        'missing_facility_details': 0,
        'incorrect_facility_details': 0,
        'errors': []
    }

    for entry in fixed:
        sel = entry.get('selected', {})
        supinfo = sel.get('supplier_info', {}) if isinstance(sel, dict) else {}
        primary = supinfo.get('primary_supplier', {})
        selected = primary.get('selected', {}) if isinstance(primary, dict) else {}
        actual_facilities = selected.get('facility_details', [])
        sid = str(selected.get('supplier_id'))
        
        expected_facilities = facility_map.get(sid, [])
        
        if sid in suppliers_with_facilities:
            # Should have facility details
            if actual_facilities:
                fulfillment_summary['fulfilled_with_facilities'] += 1
                # Check if details match
                if len(actual_facilities) != len(expected_facilities):
                    fulfillment_summary['incorrect_facility_details'] += 1
                    fulfillment_summary['errors'].append(f"Supplier {sid}: Expected {len(expected_facilities)} facilities, got {len(actual_facilities)}")
                else:
                    # Check facility IDs match
                    actual_ids = {str(f.get('id', '')) for f in actual_facilities}
                    expected_ids = {str(f.get('id', '')) for f in expected_facilities}
                    if actual_ids != expected_ids:
                        fulfillment_summary['incorrect_facility_details'] += 1
                        fulfillment_summary['errors'].append(f"Supplier {sid}: Facility IDs mismatch. Expected {expected_ids}, got {actual_ids}")
            else:
                fulfillment_summary['missing_facility_details'] += 1
                fulfillment_summary['errors'].append(f"Supplier {sid}: Missing facility details (has facilities in DB)")
        else:
            # Should not have facility details (empty list)
            if not actual_facilities:
                fulfillment_summary['fulfilled_without_facilities'] += 1
            else:
                fulfillment_summary['incorrect_facility_details'] += 1
                fulfillment_summary['errors'].append(f"Supplier {sid}: Unexpected facility details (no facilities in DB)")

    # Test edge cases: invalid supplier IDs
    invalid_ids = ['999999', 'invalid', '0', '-1']
    invalid_enriched_results = []
    for sid in invalid_ids:
        invalid_enriched_results.append({
            'selected': {
                'supplier_id': sid,
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {
                            'supplier_id': sid,
                            'facility_details': []
                        }
                    }
                }
            },
            'matched_with': []
        })
    
    # Test invalid IDs
    invalid_fixed = await ensure_facility_details_populated(invalid_enriched_results)
    for entry in invalid_fixed:
        sel = entry.get('selected', {})
        supinfo = sel.get('supplier_info', {}) if isinstance(sel, dict) else {}
        primary = supinfo.get('primary_supplier', {})
        selected = primary.get('selected', {}) if isinstance(primary, dict) else {}
        actual_facilities = selected.get('facility_details', [])
        
        # Invalid IDs should have empty facility details
        if actual_facilities:
            fulfillment_summary['errors'].append(f"Invalid supplier ID {selected.get('supplier_id')}: Got unexpected facility details")

    # Print summary
    print("=== FACILITY FULFILLMENT TEST SUMMARY ===")
    print(f"Total suppliers tested: {fulfillment_summary['total_suppliers']}")
    print(f"Suppliers with facilities in DB: {fulfillment_summary['suppliers_with_facilities_in_db']}")
    print(f"Suppliers without facilities in DB: {fulfillment_summary['suppliers_without_facilities_in_db']}")
    print(f"Correctly fulfilled with facilities: {fulfillment_summary['fulfilled_with_facilities']}")
    print(f"Correctly fulfilled without facilities: {fulfillment_summary['fulfilled_without_facilities']}")
    print(f"Missing facility details: {fulfillment_summary['missing_facility_details']}")
    print(f"Incorrect facility details: {fulfillment_summary['incorrect_facility_details']}")
    
    success_rate = ((fulfillment_summary['fulfilled_with_facilities'] + fulfillment_summary['fulfilled_without_facilities']) / fulfillment_summary['total_suppliers'] * 100)
    print(f"Overall success rate: {success_rate:.2f}%")
    
    if fulfillment_summary['errors']:
        print(f"Errors found: {len(fulfillment_summary['errors'])}")
        for error in fulfillment_summary['errors'][:10]:  # Show first 10 errors
            print(f"  - {error}")
        if len(fulfillment_summary['errors']) > 10:
            print(f"  ... and {len(fulfillment_summary['errors']) - 10} more errors")
    
    # Assertions
    assert fulfillment_summary['missing_facility_details'] == 0, f"Facility details missing for {fulfillment_summary['missing_facility_details']} suppliers that should have them"
    assert fulfillment_summary['incorrect_facility_details'] == 0, f"Incorrect facility details for {fulfillment_summary['incorrect_facility_details']} suppliers"
    
    # Ensure high success rate
    assert success_rate >= 95.0, f"Success rate too low: {success_rate:.2f}% (expected >= 95%)"


def test_variants_local_unit():
    """Unit test for variants.process_pdf_text_workflow using sample OCR text."""
    import variants as variants_mod

    sample_text = (
        "Name: Sample Shirt\n"
        "SKU: SHT-001\n"
        "Size: S,M,L\n"
        "Colors: Red,Blue\n"
        "Weight: 0.25 kg\n"
    )

    # variants.process_pdf_text_workflow is async
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    result = loop.run_until_complete(variants_mod.process_pdf_text_workflow(sample_text, headers=None))
    loop.close()

    assert isinstance(result, dict)
    assert 'variants' in result
    assert isinstance(result['variants'], list)
    # Each variant should have id, sku and attributes
    for v in result['variants']:
        assert 'id' in v and 'sku' in v and 'attributes' in v


# ==================== Tests from test_facility_batch_fetch.py ====================

@pytest.mark.asyncio
async def test_get_facility_data_batch_coercion_and_mapping(monkeypatch):
    """
    Ensure get_facility_data_batch accepts supplier IDs as strings, coerces numeric strings to ints,
    correctly queries and returns a mapping keyed by stringified supplier_id.
    """

    # Simulate DB rows: return a single facility row when supplier_ids contains integer 1463
    def behavior(params):
        # params is {'supplier_ids': [...]}
        ids = params.get('supplier_ids') if params else None
        # If int 1463 present, return a fake row with supplier_id 1463
        if ids and any((isinstance(x, int) and x == 1463) or (isinstance(x, str) and x == '1463') for x in ids):
            # Create a simple row-like object with _mapping attribute
            class Row:
                def __init__(self):
                    self._mapping = {
                        'id': 555,
                        'supplier_id': 1463,
                        'name': 'Mock Facility',
                        'address': '{}',
                        'process': '[]',
                        'active': True
                    }

            return [Row()]
        return []

    mock_engine = MockEngine(behavior)

    # Patch get_database_connection to return our mock engine
    monkeypatch.setattr(facility, 'get_database_connection', lambda: mock_engine)

    # Call with supplier id as string
    result = await facility.get_facility_data_batch(['1463'])
    assert isinstance(result, dict)
    assert '1463' in result
    assert isinstance(result['1463'], list)
    assert len(result['1463']) == 1
    assert result['1463'][0]['supplier_id'] == 1463


# ==================== Tests from test_facility_more.py ====================

def test_get_facility_details_for_supplier_various_keys():
    """Test facility detail retrieval with various key formats."""
    # facility_details_map with different key formats
    facility_map = {
        '10': [{'id': 1, 'name': 'Fac A', 'supplier_id': '10'}],
        20: [{'id': 2, 'name': 'Fac B', 'supplier_id': 20}],
        ' 30 ': [{'id': 3, 'name': 'Fac C', 'supplier_id': '30'}],
    }

    # exact string key
    res1 = get_facility_details_for_supplier('10', facility_map)
    assert isinstance(res1, list) and len(res1) == 1

    # int key
    res2 = get_facility_details_for_supplier(20, facility_map)
    assert isinstance(res2, list) and len(res2) == 1

    # padded string should resolve to '30'
    res3 = get_facility_details_for_supplier('30', facility_map)
    assert isinstance(res3, list) and len(res3) == 1

    # missing key returns empty
    res4 = get_facility_details_for_supplier('999', facility_map)
    assert res4 == []


@pytest.mark.asyncio
async def test_ensure_facility_details_populated_with_mock(monkeypatch):
    """Test facility details population with mock facility data."""
    # Prepare a mock facility module with get_facility_data_batch
    class MockFacility:
        async def get_facility_data_batch(self, supplier_ids):
            # Return facility list for '1' and '2' only
            rv = {}
            for sid in supplier_ids:
                sid_s = str(sid).strip()
                if sid_s in ['1', '2']:
                    rv[sid_s] = [{'id': int(sid_s), 'name': f'F{sid_s}', 'supplier_id': sid_s}]
            return rv

    mock_fac = MockFacility()

    # Monkeypatch get_facility_module used in main to return our mock
    import main_utils
    import main as main_module
    monkeypatch.setattr(main_utils, 'get_facility_module', lambda: mock_fac)
    # Also patch main.get_facility_module in case main imported it at module import
    monkeypatch.setattr(main_module, 'get_facility_module', lambda: mock_fac)

    # Build enriched_results with various shapes
    enriched = [
        # primary supplier_info present, empty facility details
        {
            'selected': {
                'supplier_info': {
                    'primary_supplier': {'selected': {'supplier_id': '1', 'facility_details': []}},
                    'secondary_suppliers': []
                }
            },
            'matched_with': []
        },
        # primary missing supplier_info but top-level selected supplier_id provided
        {
            'selected': {'supplier_id': '2'},
            'matched_with': []
        },
        # matched_with entries without supplier_info
        {
            'selected': {},
            'matched_with': [
                {'supplier_id': '1'},
                {'supplier_id': '999'}  # missing
            ]
        }
    ]

    fixed = await ensure_facility_details_populated(enriched)

    # Check primary entries got facility details
    s0 = fixed[0]['selected']['supplier_info']['primary_supplier']['selected']['facility_details']
    assert isinstance(s0, list) and len(s0) == 1 and s0[0]['supplier_id'] == '1'

    s1 = fixed[1]['selected']['supplier_info']['primary_supplier']['selected']['facility_details']
    assert isinstance(s1, list) and len(s1) == 1 and s1[0]['supplier_id'] == '2'

    # matched_with: first got filled, second remained empty (no data)
    mw = fixed[2]['matched_with']
    assert mw[0]['supplier_info']['primary_supplier']['selected']['facility_details'][0]['supplier_id'] == '1'
    assert mw[1].get('supplier_info') and mw[1]['supplier_info']['primary_supplier']['selected']['facility_details'] == []


# ==================== Tests from test_no_null_facility_details.py ====================

@pytest.mark.asyncio
async def test_pipeline_never_returns_null_facility_details(monkeypatch):
    """
    CI guard: run the pipeline with controlled mocks and assert the final response
    contains no None values for any `facility_details` fields (they must be lists).
    """
    import main as main_module

    # Prepare an enriched_results with variety of cases including None facility_details
    enriched_results = [
        {
            'extracted': {'component_code': 'A'},
            'matched_with': [],
            'selected': {'supplier_info': {'primary_supplier': {'selected': {'supplier_id': '1', 'facility_details': None}}}}
        },
        {
            'extracted': {'component_code': 'B'},
            'matched_with': [],
            'selected': {'supplier_info': {'primary_supplier': {'selected': {'supplier_id': '2', 'facility_details': []}}}}
        }
    ]

    async def fake_run_bom_lookup(request, pdf_bytes, xlsx_bytes):
        return {'product_details': [], 'extracted_components': [{'component_code': 'A'},{'component_code':'B'}], 'Library_API_Data': [1], 'Greenstory_Library_Data': []}

    async def fake_enrich(*args, **kwargs):
        return enriched_results

    monkeypatch.setattr(main_module, 'run_bom_lookup', fake_run_bom_lookup)
    monkeypatch.setattr(main_module, 'enrich_supplier_info_for_components', fake_enrich)
    monkeypatch.setattr(main_module, 'get_cached_client_suppliers', lambda headers, req: (None, []))
    # Use a facility module that returns nothing (simulate DB miss) and rely on pipeline fallbacks
    class MockFacilityEmpty:
        async def get_facility_data_batch(self, ids):
            return {}

        async def get_supplier_data_batch(self, ids):
            return {}

    monkeypatch.setattr(main_module, 'get_facility_module', lambda: MockFacilityEmpty())
    monkeypatch.setattr(main_module, 'build_webhook_headers_from_request', lambda req: {})

    request = SimpleNamespace(state=SimpleNamespace(company_id='103'))
    req_model = NewBOMRequest(categories=[], tracking_id='guard', webhook_url='')

    out = await main_module.run_enhanced_bom_matching(request, req_model)

    comps = out.get('extracted_data', {}).get('components', [])
    assert isinstance(comps, list)
    for c in comps:
        sel = c.get('selected', {})
        facs = sel.get('supplier_info', {}).get('primary_supplier', {}).get('selected', {}).get('facility_details')
        assert facs is not None
        assert isinstance(facs, list)
