#!/usr/bin/env python3
"""
Comprehensive Test Suite for BOM Component Matching and Supplier Enrichment

This file merges and improves all test files:
- test_all.py
- test_fuzzy_matching.py
- test_main_helpers.py
- test_units.py
- test.py
- smoke_test_match.py

Features:
- Consolidated test fixtures and mock data
- Improved test organization with classes
- Better error handling and reporting
- Comprehensive coverage of all matching flows
- Enhanced fuzzy matching tests
- Integration tests for the complete pipeline
"""

import asyncio
import json
import logging
import os
import sys
from typing import List, Dict, Any, Optional
from types import SimpleNamespace

import pytest

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Ensure repo root is on path
sys.path.append(os.path.dirname(os.path.abspath(__file__)) + os.path.sep + '..')

# Import modules under test
main = pytest.importorskip('main')
component_gs = pytest.importorskip('component_matching_gs_library')
component_client = pytest.importorskip('component_matching_client_library')
fuzzy = pytest.importorskip('fuzzy_functions')

# Test Data Constants
SAMPLE_COMPONENTS = [
    {
        "component_code": "SMP_001",
        "component_name": "Steel Bolt",
        "component_type": "fastener",
        "component_composition": "steel",
        "component_supplier": "Acme Co"
    },
    {
        "component_code": "FAB_001",
        "component_name": "Cotton Fabric",
        "component_type": "Fabric",
        "component_composition": "100% Cotton",
        "component_supplier": "ABC Textiles Ltd"
    },
    {
        "component_code": "THR_001",
        "component_name": "Polyester Thread",
        "component_type": "Thread",
        "component_composition": "100% Polyester",
        "component_supplier": "XYZ Threads Inc"
    }
]

SAMPLE_GS_LIB = [
    {
        "componentTemplate_name": "Steel Bolt",
        "supplier_id": "1001",
        "supplier_name": "Acme Co"
    },
    {
        "componentTemplate_name": "Cotton Fabric",
        "supplier_id": "2001",
        "supplier_name": "ABC Textiles Ltd"
    }
]

SAMPLE_CLIENT_LIB = [
    {
        "public_name": "Steel Bolt",
        "supplier_id": "2002",
        "supplier": {"name": "Acme Co", "id": "2002"}
    },
    {
        "public_name": "Polyester Thread",
        "supplier_id": "3002",
        "supplier": {"name": "XYZ Threads Inc", "id": "3002"}
    }
]

class MockFacility:
    """Enhanced mock facility module for testing"""

    def __init__(self):
        self._db_supplier_cache = {
            'supplier_data': {
                '10': {'id': 10, 'name': 'Acme Co', 'brand_id': '103', 'company_id': '103'},
                '20': {'id': 20, 'name': 'Other Supplier', 'brand_id': '103', 'company_id': '103'},
                '30': {'id': 30, 'name': 'ABC Textiles Ltd', 'brand_id': '103', 'company_id': '103'},
                '40': {'id': 40, 'name': 'XYZ Threads Inc', 'brand_id': '103', 'company_id': '103'}
            }
        }
        self._admin_names = ['Acme Co', 'Other Supplier', 'ABC Textiles Ltd', 'XYZ Threads Inc']

    def get_all_db_supplier_names(self) -> List[str]:
        return self._admin_names

    async def get_supplier_data_batch(self, ids: List[str]) -> Dict[str, Dict]:
        res = {}
        for i in ids:
            key = str(i)
            if key in self._db_supplier_cache['supplier_data']:
                res[key] = self._db_supplier_cache['supplier_data'][key]
        return res

    async def get_supplier_data_batch_with_company_filter(self, ids: List[str], company_id: str) -> Dict[str, Dict]:
        return await self.get_supplier_data_batch(ids)

    async def get_facility_data_batch(self, ids: List[str]) -> Dict[str, List[Dict]]:
        res = {}
        for i in ids:
            key = str(i)
            if key in self._db_supplier_cache['supplier_data']:
                res[key] = [{
                    'id': int(key) * 100,
                    'created_at': '2020-01-01',
                    'modified_at': '2020-01-02',
                    'name': f'Facility {key}',
                    'type_id': 1,
                    'process': ['cutting', 'sewing'],
                    'address': {'city': 'Mumbai', 'country': 'India'},
                    'sustainability_source': 'internal',
                    'active': True,
                    'supplier_id': int(key),
                    'verify_status': 'verified'
                }]
        return res

class MockRequest:
    """Mock request object for testing"""
    def __init__(self, company_id: str = "103"):
        self.state = SimpleNamespace(company_id=company_id)

class TestDataFactory:
    """Factory for creating test data"""

    @staticmethod
    def create_fuzzy_test_components() -> List[Dict[str, Any]]:
        return [
            {
                "component_code": "TEST_001",
                "component_name": "Organic Cotton Fabric",
                "component_type": "Fabric",
                "component_composition": "100% Organic Cotton",
                "component_supplier": "GMS Textiles Ltd",
                "is_primary": True,
                "component_weight": "200g",
                "component_weight_unit": "grams"
            },
            {
                "component_code": "TEST_002",
                "component_name": "Recycled Polyester Thread",
                "component_type": "Thread",
                "component_composition": "100% Recycled Polyester",
                "component_supplier": "Epyllion Fabrics Corporation",
                "is_primary": False,
                "component_weight": "50g",
                "component_weight_unit": "grams"
            }
        ]

    @staticmethod
    def create_fuzzy_match_results() -> List[Dict[str, Any]]:
        return [
            {
                "extracted": {
                    "component_code": "TEST_001",
                    "component_name": "Organic Cotton Fabric",
                    "component_supplier": "GMS Textiles Ltd"
                },
                "matched_with": [],
                "selected": {
                    "id": "match_001_1",
                    "internal_name": "Organic Cotton Fabric Match 1",
                    "supplier_id": None,
                    "match_score": 0.85,
                    "supplier_name": "GMS Textiles Ltd"
                },
                "match_source": "GreenStory Library"
            }
        ]

    @staticmethod
    def create_mock_client_suppliers() -> List[Dict[str, Any]]:
        return [
            {
                "supplier": {
                    "id": "1165",
                    "name": "GMS Textiles Limited",
                    "brand_id": "103",
                    "company_id": "103"
                }
            },
            {
                "supplier": {
                    "id": "1161",
                    "name": "Epyllion Fabrics Ltd",
                    "brand_id": "103",
                    "company_id": "103"
                }
            }
        ]

class TestBase:
    """Base class for tests with common setup"""

    @pytest.fixture(autouse=True)
    def setup_facility_mock(self, monkeypatch):
        """Setup mock facility module for all tests"""
        mock_facility = MockFacility()
        monkeypatch.setattr(main, 'get_facility_module', lambda: mock_facility)
        return mock_facility

    @pytest.fixture
    def mock_request(self):
        """Create mock request object"""
        return MockRequest()

    @pytest.fixture
    def mock_rapidfuzz(self, monkeypatch):
        """Mock rapidfuzz for fuzzy matching tests"""
        def default_extract(query, choices, limit=3):
            if not choices:
                return []
            return [(choices[0], 80, 0)]

        process_ns = SimpleNamespace(extract=default_extract)
        rapid_ns = SimpleNamespace(process=process_ns)
        monkeypatch.setitem(sys.modules, 'rapidfuzz', rapid_ns)
        yield process_ns

class TestBasicMatching(TestBase):
    """Test basic component matching functionality"""

    def test_match_components_with_gs_library(self):
        """Test synchronous GS library component matching"""
        results = component_gs.match_components_with_gs_library(SAMPLE_COMPONENTS, SAMPLE_GS_LIB)
        assert isinstance(results, list)
        assert len(results) == len(SAMPLE_COMPONENTS)

        # Check first result structure
        result = results[0]
        assert 'selected' in result or 'matched_with' in result

    @pytest.mark.asyncio
    async def test_match_components_with_client_library(self):
        """Test async client library matcher"""
        headers = {'authorization': 'Bearer test_token'}
        results = await component_client.match_components_with_client_library(
            SAMPLE_COMPONENTS, SAMPLE_CLIENT_LIB, headers
        )
        assert isinstance(results, list)
        assert len(results) == len(SAMPLE_COMPONENTS)

    def test_normalize_supplier_name(self):
        """Test supplier name normalization"""
        test_cases = [
            ('Acme Co Ltd.', 'acme'),
            ('ABC Textiles Ltd', 'abc'),
            ('XYZ Corp.', 'xyz')
        ]

        for input_name, expected in test_cases:
            normalized = main.normalize_supplier_name(input_name)
            assert isinstance(normalized, str)
            assert expected in normalized.lower()

class TestFuzzyMatching(TestBase):
    """Test fuzzy matching functionality"""

    @pytest.mark.asyncio
    async def test_fuzzy_matching_with_facility_details(self, mock_request, mock_rapidfuzz, monkeypatch):
        """Test fuzzy matching with facility details population"""
        # Override extract to return high scores for fuzzy matches
        def extract_override(query, choices, limit=3):
            if 'gms' in query.lower():
                return [(choices[0], 85, 0)]  # High score for GMS match
            return [(choices[0], 40, 0)]  # Low score for others

        monkeypatch.setattr(sys.modules['rapidfuzz'].process, 'extract', extract_override)

        components = TestDataFactory.create_fuzzy_test_components()
        match_results = TestDataFactory.create_fuzzy_match_results()
        client_suppliers = TestDataFactory.create_mock_client_suppliers()

        enriched = await main.enrich_supplier_info_for_components(
            components=components,
            match_results=match_results,
            gs_match_results=None,
            request=mock_request,
            client_suppliers_full=client_suppliers
        )

        assert isinstance(enriched, list)
        assert len(enriched) > 0

        # Check fuzzy matching results
        if enriched and enriched[0] and enriched[0].get('selected'):
            sel = enriched[0]['selected']
            if sel.get('supplier_info'):
                primary = sel['supplier_info']['primary_supplier']
                matched_with = primary.get('matched_with', [])
                assert len(matched_with) >= 1

    @pytest.mark.asyncio
    async def test_fuzzy_thresholds_with_mocked_rapidfuzz(self, mock_rapidfuzz, monkeypatch):
        """Test fuzzy matching with different score thresholds"""
        def extract_override(query, choices, limit=3):
            if 'acme' in query.lower():
                return [(choices[0], 80, 0)]  # High score
            return [(choices[0], 40, 0)]  # Low score

        monkeypatch.setattr(sys.modules['rapidfuzz'].process, 'extract', extract_override)

        components = [{'component_name': 'X', 'component_supplier': 'Acme Co'}]
        match_results = [{
            'extracted': components[0],
            'matched_with': [],
            'selected': {'supplier_id': None, 'supplier_name': 'Acme Co', 'match_score': 0.5},
            'match_source': 'GreenStory Library'
        }]

        mock_request = MockRequest()
        client_suppliers_full = [{'supplier': {'id': '10', 'name': 'Acme Co', 'brand_id': '103', 'company_id': '103'}}]

        enriched = await main.enrich_supplier_info_for_components(
            components=components,
            match_results=match_results,
            gs_match_results=None,
            request=mock_request,
            client_suppliers_full=client_suppliers_full
        )

        assert isinstance(enriched, list)

class TestSupplierInfo(TestBase):
    """Test supplier information creation and assignment"""

    def test_determine_match_status_variations(self):
        """Test match status determination logic"""
        test_cases = [
            (None, 0.5, "No Match"),
            ({'selected': {'supplier_id': None}, 'match_source': 'GreenStory Library'}, 0.2, "No Match"),
            ({'selected': {'supplier_id': '10'}, 'match_source': 'Client Library'}, 0.5, "Client Library"),
            ({'selected': {'supplier_id': None}, 'match_source': 'GreenStory Library'}, 0.65, "GreenStory Library")
        ]

        for result, threshold, expected in test_cases:
            status = main.determine_match_status(result, threshold)
            assert status == expected

    def test_create_consistent_supplier_info_populates_matched_with_and_facilities(self):
        """Test supplier info creation with fuzzy matches and facilities"""
        fuzzy_matches = [
            {"supplier_id": '10', "supplier_name": 'Acme Co', "match_score": 0.9, "rank": 1, "match_source": 'CLIENT_LIBRARY'},
            {"supplier_id": '20', "supplier_name": 'Other Supplier', "match_score": 0.7, "rank": 2, "match_source": 'admin_suppliers'}
        ]

        facility_details_map = {
            '10': [{'id': 1000, 'name': 'Facility 10', 'type_id': 1, 'process': [], 'address': {}}],
            '20': [{'id': 2000, 'name': 'Facility 20', 'type_id': 1, 'process': [], 'address': {}}]
        }

        result = main.create_consistent_supplier_info(
            supplier_id='10',
            facility_details=facility_details_map.get('10', []),
            match_percentage=90,
            match_status='Client Library',
            original_supplier_id=None,
            match_result=None,
            fuzzy_matches=fuzzy_matches,
            facility_details_map=facility_details_map
        )

        assert 'primary_supplier' in result
        matched = result['primary_supplier']['matched_with']
        assert isinstance(matched, list)
        assert len(matched) == 2

        # Verify facility details are populated
        expected0 = main.get_facility_details_for_supplier('10', facility_details_map)
        expected1 = main.get_facility_details_for_supplier('20', facility_details_map)
        assert matched[0]['facility_details'] == expected0
        assert matched[1]['facility_details'] == expected1

    @pytest.mark.asyncio
    async def test_ensure_facility_details_populated_and_integration(self, mock_request):
        """Test facility details population in integration scenario"""
        components = [{'component_name': 'X', 'component_supplier': 'Acme Co'}]
        match_results = [{
            'extracted': components[0],
            'matched_with': [],
            'selected': {
                'supplier_id': '10',
                'match_score': 0.9,
                'supplier_info': {
                    'primary_supplier': {
                        'selected': {'supplier_id': '10', 'facility_details': []},
                        'matched_with': []
                    },
                    'secondary_suppliers': [],
                    'match_status': {'match_percentage': '90', 'match_status': 'Client Library'}
                }
            },
            'match_source': 'Client Library'
        }]

        enriched = await main.ensure_facility_details_populated(match_results)
        assert isinstance(enriched, list)
        assert enriched[0]['selected']['supplier_info']['primary_supplier']['selected']['facility_details'] != []

class TestIntegration(TestBase):
    """Integration tests for the complete pipeline"""

    @pytest.mark.asyncio
    async def test_complete_supplier_matching_flow(self, mock_request):
        """Test the complete supplier matching and enrichment flow"""
        components = SAMPLE_COMPONENTS
        client_suppliers_full = [
            {'supplier': {'id': '10', 'name': 'Acme Co', 'brand_id': '103', 'company_id': '103'}},
            {'supplier': {'id': '30', 'name': 'ABC Textiles Ltd', 'brand_id': '103', 'company_id': '103'}}
        ]

        # Mock match results
        match_results = [
            {
                'extracted': components[0],
                'matched_with': [],
                'selected': {
                    'supplier_id': '10',
                    'match_score': 0.9,
                    'supplier_name': 'Acme Co'
                },
                'match_source': 'Client Library'
            },
            {
                'extracted': components[1],
                'matched_with': [],
                'selected': {
                    'supplier_id': None,
                    'match_score': 0.8,
                    'supplier_name': 'ABC Textiles Ltd'
                },
                'match_source': 'GreenStory Library'
            }
        ]

        enriched = await main.enrich_supplier_info_for_components(
            components=components,
            match_results=match_results,
            gs_match_results=None,
            request=mock_request,
            client_suppliers_full=client_suppliers_full
        )

        assert isinstance(enriched, list)
        assert len(enriched) == len(components)

        # Validate structure
        for result in enriched:
            if result and result.get('selected'):
                sel = result['selected']
                if sel.get('supplier_info'):
                    primary = sel['supplier_info']['primary_supplier']
                    assert 'selected' in primary
                    assert isinstance(primary['selected'].get('facility_details', []), list)

    @pytest.mark.asyncio
    async def test_enrich_supplier_info_for_components_minimal(self, mock_request):
        """Test minimal supplier enrichment scenario"""
        components = [{"component_code": "T_1", "component_name": "Test Item", "component_supplier": "Acme Co"}]
        match_results = [{
            "extracted": components[0],
            "matched_with": [],
            "selected": {
                "id": "sel_1",
                "internal_name": "Test Item",
                "supplier_id": None,
                "supplier_name": "Acme Co",
                "match_score": 0.8
            },
            "match_source": "GreenStory Library"
        }]

        client_suppliers_full = [{'supplier': {'id': '10', 'name': 'Acme Co', 'brand_id': '103', 'company_id': '103'}}]

        enriched = await main.enrich_supplier_info_for_components(
            components=components,
            match_results=match_results,
            gs_match_results=None,
            request=mock_request,
            client_suppliers_full=client_suppliers_full
        )

        assert enriched is None or isinstance(enriched, list)

class TestSmoke(TestBase):
    """Smoke tests to ensure basic functionality"""

    def test_smoke_test_match_script_runs(self):
        """Ensure smoke test script can be imported"""
        try:
            import smoke_test_match
            # Don't run the script's main execution, just test import
            assert hasattr(smoke_test_match, '__file__')
        except ImportError:
            pytest.skip("smoke_test_match module not available")

    def test_imports_work(self):
        """Test that all required modules can be imported"""
        modules_to_test = [
            'main',
            'component_matching_gs_library',
            'component_matching_client_library',
            'fuzzy_functions'
        ]

        for module_name in modules_to_test:
            try:
                __import__(module_name)
            except ImportError as e:
                pytest.fail(f"Failed to import {module_name}: {e}")

class TestUtils:
    """Utility tests"""

    def test_test_data_factory(self):
        """Test that test data factory creates valid data"""
        components = TestDataFactory.create_fuzzy_test_components()
        assert isinstance(components, list)
        assert len(components) > 0
        assert all(isinstance(c, dict) for c in components)
        assert all('component_supplier' in c for c in components)

    def test_mock_facility(self):
        """Test mock facility functionality"""
        facility = MockFacility()
        names = facility.get_all_db_supplier_names()
        assert isinstance(names, list)
        assert len(names) > 0

        # Test async methods
        async def test_async():
            data = await facility.get_supplier_data_batch(['10'])
            assert isinstance(data, dict)
            assert '10' in data

        asyncio.run(test_async())

# Standalone test functions for direct execution
async def run_smoke_test():
    """Run a quick smoke test of the matching functionality"""
    print("🧪 Running Smoke Test...")

    try:
        # Test basic imports
        print("✓ Testing imports...")
        import main
        import component_matching_gs_library as gs_lib
        import component_matching_client_library as client_lib

        # Test basic matching
        print("✓ Testing GS library matching...")
        gs_results = gs_lib.match_components_with_gs_library(SAMPLE_COMPONENTS[:1], SAMPLE_GS_LIB[:1])
        assert isinstance(gs_results, list)

        print("✓ Testing client library matching...")
        client_results = await client_lib.match_components_with_client_library(
            SAMPLE_COMPONENTS[:1], SAMPLE_CLIENT_LIB[:1], {}
        )
        assert isinstance(client_results, list)

        print("✅ Smoke test passed!")
        return True

    except Exception as e:
        print(f"❌ Smoke test failed: {e}")
        return False

def save_test_results(results: List[Dict[str, Any]], filename: str = "test_results.json"):
    """Save test results to JSON file"""
    try:
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(results, f, indent=2, ensure_ascii=False, default=str)
        print(f"💾 Test results saved to: {filename}")
    except Exception as e:
        print(f"⚠️ Failed to save results: {e}")

if __name__ == "__main__":
    # Run smoke test when executed directly
    print("=== Comprehensive Test Suite ===")
    success = asyncio.run(run_smoke_test())
    print(f"\nTest result: {'PASSED' if success else 'FAILED'}")

    # Run pytest if available
    try:
        import pytest
        print("\nRunning pytest suite...")
        pytest.main([__file__, "-v"])
    except ImportError:
        print("pytest not available, skipping automated test run")
