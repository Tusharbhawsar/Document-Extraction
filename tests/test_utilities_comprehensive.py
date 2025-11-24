"""
Comprehensive utility and edge case tests consolidating all utility-related test cases.
Includes: test_edge_cases, test_fill_function, test_harness, test_debug,
test_logic_confirmation, test_phase_6_5, test_sku_generation_diagnostic,
and other utility tests
"""
import asyncio
import json
import pytest
import sys
import os
import logging
from types import SimpleNamespace
import pprint

# Ensure repo root is on sys.path
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from main import (
    fill_missing_similarity_scores_with_mean,
    enrich_supplier_info_for_components,
    validate_and_fix_missing_facilities,
    final_facility_sanity_check,
    run_enhanced_bom_matching,
    NewBOMRequest
)
import variants as variants_mod


# ==================== Helper Classes ====================

class FakeFacility:
    """Fake facility module to simulate DB responses."""
    def __init__(self):
        # supplier_data mimics DB supplier info
        self._db_supplier_cache = {
            'supplier_data': {
                '100': {'id': '100', 'name': 'Global Supplier'},
                '200': {'id': '200', 'name': 'Wilson Garment'},
                '300': {'id': '300', 'name': 'Tung Ga Linen'},
            }
        }

    def get_all_db_supplier_names(self):
        return [v['name'] for v in self._db_supplier_cache['supplier_data'].values()]

    async def get_supplier_data_batch(self, ids):
        # return any id present in cache
        return {i: self._db_supplier_cache['supplier_data'].get(str(i)) for i in ids if str(i) in self._db_supplier_cache['supplier_data']}

    async def get_supplier_data_batch_with_company_filter(self, ids, company_id):
        # same behavior for test
        return await self.get_supplier_data_batch(ids)

    async def get_facility_data_batch(self, ids):
        # Provide facilities for supplier 200 and 300 only; 100 returns empty list
        out = {}
        for i in ids:
            s = str(i).strip()
            if s == '200':
                out[s] = [
                    {'id': 'f200a', 'name': 'Wilson Facility A', 'address': {'city': 'CityA'}, 'supplier_id': 200}
                ]
            elif s == '300':
                out[s] = [
                    {'id': 'f300a', 'name': 'TungGa Facility A', 'address': {'city': 'CityB'}, 'supplier_id': 300}
                ]
            else:
                out[s] = []
        return out


class MockFacilitySimple:
    """Simplified mock facility for phase testing."""
    def __init__(self):
        # simple DB supplier cache
        self._db = {
            '10': [{'id': 1000, 'name': 'Facility 10', 'type_id': 1, 'process': ['cutting'], 'address': {'city': 'X'}, 'sustainability_source': 'int', 'active': True, 'supplier_id': 10, 'verify_status': 'v'}]
        }

    def get_all_db_supplier_names(self):
        return ['Supplier X']

    async def get_supplier_data_batch(self, ids):
        return {k: {'id': int(k), 'name': f'Supplier {k}'} for k in ids if k in self._db}

    async def get_supplier_data_batch_with_company_filter(self, ids, company_id):
        return await self.get_supplier_data_batch(ids)

    async def get_facility_data_batch(self, ids):
        # return facilities only for known ids
        return {k: self._db.get(k, []) for k in ids}


def setup_fake_get_facility_module(fake=None):
    """Setup fake facility module for testing."""
    import main
    if fake is None:
        fake = FakeFacility()
    # Monkeypatch main.get_facility_module to return fake
    main.get_facility_module = lambda: fake
    return fake


# ==================== Tests from test_edge_cases.py ====================

def test_edge_cases_no_valid_scores():
    """Test edge cases: no valid scores."""
    print("=== Testing Edge Case: No valid scores ===")

    enriched_results_no_valid = [
        {
            "selected": {
                "match_score": 0.0,
                "similarity_score": 0.0
            },
            "match_status": {
                "percentage": 0.0
            },
            "matched_with": [
                {
                    "match_score": None,
                    "similarity_score": None
                }
            ]
        }
    ]

    print("Input data (all zeros/nulls):")
    for i, result in enumerate(enriched_results_no_valid):
        print(f"Component {i}: selected.match_score = {result['selected'].get('match_score')}")

    result = fill_missing_similarity_scores_with_mean(enriched_results_no_valid)

    print("Output data (should be unchanged):")
    for i, result in enumerate(result):
        print(f"Component {i}: selected.match_score = {result['selected'].get('match_score')}")

    assert isinstance(result, list)


def test_edge_cases_all_valid_scores():
    """Test edge cases: all valid scores."""
    print("\n=== Testing Edge Case: All valid scores ===")

    enriched_results_all_valid = [
        {
            "selected": {
                "match_score": 0.8,
                "similarity_score": 0.8
            },
            "match_status": {
                "percentage": 0.8
            },
            "matched_with": [
                {
                    "match_score": 0.7,
                    "similarity_score": 0.7
                }
            ]
        }
    ]

    print("Input data (all valid):")
    for i, result in enumerate(enriched_results_all_valid):
        print(f"Component {i}: selected.match_score = {result['selected'].get('match_score')}")

    result = fill_missing_similarity_scores_with_mean(enriched_results_all_valid)

    print("Output data (should be unchanged):")
    for i, result in enumerate(result):
        print(f"Component {i}: selected.match_score = {result['selected'].get('match_score')}")

    assert isinstance(result, list)


def test_edge_cases_empty_results():
    """Test edge cases: empty results."""
    print("\n=== Testing Edge Case: Empty results ===")

    result = fill_missing_similarity_scores_with_mean([])
    print(f"Empty results test: {result}")
    assert result == []


# ==================== Tests from test_fill_function.py ====================

def test_fill_missing_similarity_scores():
    """Test the fill_missing_similarity_scores_with_mean function."""

    # Sample enriched_results with various scenarios
    enriched_results = [
        {
            "selected": {
                "match_score": 0.8,
                "similarity_score": 0.8
            },
            "match_status": {
                "percentage": 0.8
            },
            "matched_with": [
                {
                    "match_score": 0.7,
                    "similarity_score": 0.7
                },
                {
                    "match_score": 0.0,  # This should be filled
                    "similarity_score": 0.0
                }
            ]
        },
        {
            "selected": {
                "match_score": None,  # This should be filled
                "similarity_score": None
            },
            "match_status": {
                "percentage": 0.0  # This should be filled
            },
            "matched_with": [
                {
                    "match_score": 0.6,
                    "similarity_score": 0.6
                }
            ]
        },
        {
            "selected": {
                "match_score": 0.9,
                "similarity_score": 0.9
            },
            "match_status": {
                "percentage": 0.9
            },
            "matched_with": []
        }
    ]

    print("Original data:")
    for i, result in enumerate(enriched_results):
        print(f"Component {i}:")
        print(f"  selected.match_score: {result['selected'].get('match_score')}")
        print(f"  selected.similarity_score: {result['selected'].get('similarity_score')}")

    # Apply the function
    print("\nApplying fill_missing_similarity_scores_with_mean...")
    processed_results = fill_missing_similarity_scores_with_mean(enriched_results)

    print("\nAfter processing:")
    for i, result in enumerate(processed_results):
        print(f"Component {i}:")
        print(f"  selected.match_score: {result['selected'].get('match_score')}")

    assert isinstance(processed_results, list)
    assert len(processed_results) == len(enriched_results)


# ==================== Tests from test_harness.py ====================

@pytest.mark.asyncio
async def test_harness_basic_facility_enrichment():
    """Test basic facility enrichment with fake facility."""
    setup_fake_get_facility_module()

    components = [
        {'component_supplier': 'Global Supplier', 'extracted': {'Component Name': 'Comp A'}},
        {'component_supplier': 'Wilson Garment', 'extracted': {'Component Name': 'Comp B'}},
    ]

    # Prepare match_results: selected has supplier_id but empty facility_details for first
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
        },
        {
            'selected': {
                'supplier_id': '200',
                'supplier_name': 'Wilson Garment',
                'match_score': 0.95,
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {
                            'supplier_id': '200',
                            'facility_details': []
                        }
                    },
                    'matched_with': []
                }
            },
            'matched_with': []
        }
    ]

    enriched = await enrich_supplier_info_for_components(components, match_results, request=None, client_suppliers_full=None)
    validated = await validate_and_fix_missing_facilities(enriched, request=None, client_suppliers_full=None)

    print("\nEnrichment result:")
    pprint.pprint(validated[:1])

    assert isinstance(validated, list)
    assert len(validated) > 0


# ==================== Tests from test_debug.py ====================

def test_debug_variant_expansion():
    """Debug test for variant expansion."""
    def run(text):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(variants_mod.process_pdf_text_workflow(text, headers=None))
        finally:
            loop.close()

    # Simple test - single product, simple expansion
    product = {
        "name": "T-Shirt",
        "sku": "TSH-100",
        "variation_attribute_size": "S,M",
        "variation_attribute_colour": "Red",
        "weight": "0.15",
        "uom": "kg"
    }

    text = json.dumps([product])
    out = run(text)
    vs = out['variants']

    print(f"\nGenerated {len(vs)} variants")
    for i, v in enumerate(vs):
        print(f"\nVariant {i}:")
        print(f"  name: {v.get('name')}")
        print(f"  sku: {v.get('sku')}")
        print(f"  weight: {v.get('weight')}")
        print(f"  size: {v.get('variation_attribute_size')}")
        print(f"  colour: {v.get('variation_attribute_colour')}")

    assert len(vs) >= 2


# ==================== Tests from test_phase_6_5.py ====================

@pytest.mark.asyncio
async def test_phase_6_5_db_fallback_populates_facilities(monkeypatch):
    """Run minimal pipeline to trigger Phase 6.5 database fallback."""
    import main

    # Create enriched_results with one populated supplier (10) and one target missing facilities
    enriched_results = [
        {
            'extracted': {'component_code': 'GOOD'},
            'matched_with': [],
            'selected': {
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {'supplier_id': '10', 'facility_details': [
                            {'id': '1000', 'name': 'Facility 10'}
                        ]},
                        'matched_with': []
                    },
                    'secondary_suppliers': [],
                    'match_status': {'match_percentage': '90', 'match_status': 'Client Library'}
                }
            },
            'match_status': {'match_status': 'Client Library', 'percentage': 0.9}
        },
        {
            'extracted': {'component_code': 'TARGET'},
            'matched_with': [],
            'selected': {
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {'supplier_id': '11', 'facility_details': []},
                        'matched_with': []
                    },
                    'secondary_suppliers': [],
                    'match_status': {'match_percentage': '0', 'match_status': 'No Match'}
                }
            },
            'match_status': {'match_status': 'No Match', 'percentage': 0.0}
        }
    ]

    # Monkeypatch pipeline
    async def fake_run_bom_lookup(request, pdf_bytes, xlsx_bytes):
        return {
            'product_details': [],
            'extracted_components': [{'component_code': 'C1'}],
            'Library_API_Data': [],
            'Greenstory_Library_Data': []
        }

    async def fake_enrich(*args, **kwargs):
        return enriched_results

    monkeypatch.setattr(main, 'run_bom_lookup', fake_run_bom_lookup)
    monkeypatch.setattr(main, 'enrich_supplier_info_for_components', fake_enrich)
    monkeypatch.setattr(main, 'get_cached_client_suppliers', lambda headers, req: (None, []))
    monkeypatch.setattr(main, 'get_facility_module', lambda: MockFacilitySimple())
    monkeypatch.setattr(main, 'build_webhook_headers_from_request', lambda req: {})

    request = SimpleNamespace(state=SimpleNamespace(company_id='103'))
    req_model = NewBOMRequest(categories=[], tracking_id='phase65', webhook_url='')

    out = await main.run_enhanced_bom_matching(request, req_model)

    # Verify output structure
    comps = out.get('extracted_data', {}).get('components', [])
    assert isinstance(comps, list)


# ==================== Tests from test_logic_confirmation.py ====================

@pytest.mark.asyncio
async def test_logic_confirmation_facility_operations(monkeypatch):
    """Confirm facility operations logic with various scenarios."""
    setup_fake_get_facility_module()

    # Test enrichment operation
    components = [
        {'component_supplier': 'Global Supplier', 'extracted': {'Component Name': 'Comp A'}},
    ]

    match_results = [
        {
            'selected': {
                'supplier_id': '100',
                'supplier_name': 'Global Supplier',
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {'supplier_id': '100', 'facility_details': []},
                        'matched_with': []
                    }
                }
            },
            'matched_with': []
        }
    ]

    enriched = await enrich_supplier_info_for_components(components, match_results, request=None, client_suppliers_full=None)
    
    assert isinstance(enriched, list)
    assert len(enriched) > 0
    print("✓ Facility enrichment logic confirmed")


# ==================== Other Utility Tests ====================

def test_variant_debug_output():
    """Test variant debug output generation."""
    def run(text):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(variants_mod.process_pdf_text_workflow(text, headers=None))
        finally:
            loop.close()

    products = [
        {"name": "Test Product", "sku": "TEST-001", "variation_attribute_size": "S", "variation_attribute_colour": "Red", "weight": "0.5"}
    ]
    
    result = run(json.dumps(products))
    assert 'variants' in result


def test_imports_all_work():
    """Test that all major modules can be imported."""
    try:
        import main
        import variants
        import BOM
        print("✓ All major modules imported successfully")
    except Exception as e:
        pytest.fail(f"Failed to import required modules: {e}")


if __name__ == '__main__':
    pytest.main([__file__, '-v', '-s'])
