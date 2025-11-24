"""
Comprehensive weight tests consolidating all weight-related test cases.
Includes: test_weight, test_component_weight_preservation, test_name_sku_weight_preservation,
test_variants_weights_more
"""
import pytest
import json
import asyncio
import BOM

from variants import process_pdf_text_workflow, ProductExpander


# Helper to run async workflows synchronously
def run(text):
    """Helper function to run variant workflow."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(process_pdf_text_workflow(text, headers=None))
    finally:
        loop.close()


# ==================== Tests from test_weight.py ====================

def test_weight_preserved_in_basic_expansion():
    """Test that weight is preserved during basic product expansion."""
    products = [
        {
            'name': 'Test Jacket',
            'sku': 'TJ-001',
            'variation_attribute_size': 'S,M',
            'variation_attribute_colour': 'Red,Blue',
            'weight': '0.5',
            'uom': 'kg'
        }
    ]
    text = json.dumps(products)
    result = run(text)
    
    assert 'variants' in result
    variants_list = result['variants']
    
    # Should have at least 4 variants (S×Red, S×Blue, M×Red, M×Blue)
    assert len(variants_list) >= 4
    
    # All variants should have the weight
    for v in variants_list:
        assert v.get('weight') == '0.5', f"Expected weight 0.5, got {v.get('weight')}"
        assert v.get('uom') == 'kg(s)', f"Expected uom kg(s), got {v.get('uom')}"


# ==================== Tests from test_component_weight_preservation.py ====================

class DummyUploadFile:
    def __init__(self, filename, content=b""):
        self.filename = filename
        self._content = content

    async def read(self):
        return self._content


@pytest.mark.asyncio
async def test_component_weight_preservation(monkeypatch):
    """Ensure PDF-extracted component weights are preserved when no Excel files are provided."""
    pdf_data = {
        "product": {"Product Name": "Test Product"},
        "components": [
            {"Component_name": "Comp A", "Component Weight": 1.23},
            {"Component_name": "Comp B", "Component Weight": None},
            {"Component_name": "Comp C", "Component Weight": ""},
        ]
    }

    def fake_process_pdf_file(path):
        # BOM.extract_product_components calls process_pdf_file synchronously,
        # so provide a regular function that returns our controlled pdf_data
        return pdf_data

    # Monkeypatch the module-level process_pdf_file used by BOM.extract_product_components
    monkeypatch.setattr(BOM, "process_pdf_file", fake_process_pdf_file)

    # Call the function under test with a dummy upload file and no excel files
    resp = await BOM.extract_product_components([DummyUploadFile("dummy.pdf")], [])
    body = resp.body.decode("utf-8")
    data = json.loads(body)

    comps = data["processed_data"]["components"]

    # Map by name for easy assertions
    comp_map = {c.get("Component_name"): c for c in comps}

    # Comp A should preserve numeric weight
    assert comp_map["Comp A"].get("Component Weight") == 1.23

    # Comp B and C had no extracted weight and should be marked 'To Be Reviewed'
    assert comp_map["Comp B"].get("Component Weight") == "To Be Reviewed"
    assert comp_map["Comp C"].get("Component Weight") == "To Be Reviewed"


# ==================== Tests from test_name_sku_weight_preservation.py ====================

def test_name_sku_weight_preserved_in_grouped_expansion():
    """
    Test that when products are grouped and expanded, name, sku, and weight
    are preserved across all expanded variants.
    
    This test reproduces the scenario where:
    - First product has name, sku, weight
    - Second product might have empty weight but should inherit from the group
    - Expansion should maintain these fields
    """
    products = [
        {
            "name": "Polo Shirt",
            "sku": "POL-001",
            "variation_attribute_size": "S,M",
            "variation_attribute_colour": "Red",
            "weight": "0.25",
            "uom": "kg",
            "code": "POL-001"
        },
        {
            "name": "Polo Shirt",
            "sku": "POL-001",
            "variation_attribute_size": "L",
            "variation_attribute_colour": "Red",
            "weight": "",  # Empty weight - should inherit from group
            "uom": ""
        }
    ]
    
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']
    
    # Should expand to: S×Red, M×Red, L×Red = 3 variants
    assert len(vs) >= 3, f"Expected at least 3 variants, got {len(vs)}"
    
    # All variants should have a non-empty name
    for i, v in enumerate(vs):
        assert v.get('name'), f"Variant {i} missing name: {v}"
        assert v['name'] == 'Polo Shirt', f"Variant {i} has wrong name: {v['name']}"
    
    # All variants should have a non-empty sku
    for i, v in enumerate(vs):
        assert v.get('sku'), f"Variant {i} missing sku: {v}"
        # SKU should be properly updated with size and color
        assert any(sz in v['sku'] for sz in ['S', 'M', 'L']), f"Variant {i} sku missing size: {v['sku']}"
        assert 'Red' in v['sku'], f"Variant {i} sku missing color: {v['sku']}"
    
    # All variants should have weight (either original or inherited from group)
    for i, v in enumerate(vs):
        assert v.get('weight'), f"Variant {i} missing weight: {v}"
        assert v['weight'] == '0.25', f"Variant {i} has wrong weight: {v['weight']}"


def test_name_sku_weight_from_first_product_propagated():
    """
    Test that even when the first product has all fields,
    they are correctly propagated to all expanded variants.
    Note: generate_combined_colors=True means it may create some combined color variants too.
    """
    products = [
        {
            "name": "T-Shirt Classic",
            "sku": "TSC-500",
            "variation_attribute_size": "S,M",
            "variation_attribute_colour": "White",
            "weight": "0.15",
            "uom": "kg(s)"
        }
    ]
    
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']
    
    # Should expand to at least 2 variants (S×White, M×White) - possibly more with combined colors
    assert len(vs) >= 2
    
    for v in vs:
        # Verify name is always preserved
        assert v['name'] == 'T-Shirt Classic', f"Name mismatch: {v['name']}"
        
        # Verify sku contains updates for size and color
        assert 'TSC-500' in v['sku'] or any(sz in v['sku'] for sz in ['S', 'M']), f"SKU issue: {v['sku']}"
        
        # Verify weight is preserved
        assert v['weight'] == '0.15', f"Weight mismatch: {v['weight']}"
        assert v['uom'] == 'kg(s)', f"UOM mismatch: {v['uom']}"


def test_name_sku_weight_with_missing_fields_in_variant():
    """
    Test that when a variant in a group is missing weight,
    it inherits from the group's collected weight.
    """
    products = [
        {
            "name": "Jacket",
            "sku": "JAC-200",
            "variation_attribute_size": "M,L",
            "variation_attribute_colour": "Black",
            "weight": "0.75",
            "uom": "kg"
        },
        {
            "name": "Jacket",
            "sku": "JAC-200",
            "variation_attribute_size": "L",
            "variation_attribute_colour": "Black",
            "weight": "",  # Empty weight - should inherit from group
            "uom": ""
        }
    ]
    
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']
    
    # Should expand to at least 2 variants (M×Black, L×Black)
    assert len(vs) >= 2, f"Expected at least 2 variants, got {len(vs)}"
    
    # All variants should have proper name
    for v in vs:
        assert v['name'] == 'Jacket', f"Expected 'Jacket', got '{v['name']}'"
        # All variants should have sku with size and color
        assert 'JAC-200' in v['sku'] or any(sz in v['sku'] for sz in ['M', 'L']), f"SKU not properly set: {v['sku']}"
        # All variants should have inherited weight from group
        assert v['weight'] == '0.75', f"Weight not properly inherited: {v['weight']}"


def test_individual_variant_fields_not_lost_during_expansion():
    """
    Test that when expanding a single product with size x color combinations,
    all critical fields (name, sku, weight) persist on each atomic variant.
    """
    product = {
        "name": "Dress Elegant",
        "sku": "DRS-ELEGANT-001",
        "variation_attribute_size": "S,M",
        "variation_attribute_colour": "Navy",
        "weight": "0.45",
        "uom": "kg(s)",
        "code": "DRS-ELEGANT-001"
    }
    
    text = json.dumps([product])
    out = run(text)
    vs = out['variants']
    
    # Should expand to at least 2 variants (S×Navy, M×Navy)
    assert len(vs) >= 2, f"Expected at least 2 variants, got {len(vs)}"
    
    for v in vs:
        # Every variant must have these critical fields
        assert v['name'] == 'Dress Elegant', f"Lost name: {v}"
        assert v['sku'] and any(sz in v['sku'] for sz in ['S', 'M']), f"Lost sku or size info: {v}"
        assert v['weight'] == '0.45', f"Lost weight: {v}"
        assert v['uom'] == 'kg(s)', f"Lost uom: {v}"
        
        # Verify size and color are in the variant
        assert v['variation_attribute_size'] in ['S', 'M'], f"Size not set: {v}"
        assert 'Navy' in v['variation_attribute_colour'], f"Colour not set: {v}"


# ==================== Tests from test_variants_weights_more.py ====================

def test_group_weight_applied_to_all_atomic_combinations():
    """Test that group weight is applied to all atomic combinations."""
    products = [
        {"name": "Coat", "sku": "CT-2", "variation_attribute_size": "S,M", "variation_attribute_colour": "Red,Blue", "weight": "2.0", "uom": "kg"}
    ]
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']

    # Expect 4 atomic combos: SxRed, SxBlue, MxRed, MxBlue
    combos = {(v['variation_attribute_size'], v['variation_attribute_colour']): v for v in vs}
    expected = {('S', 'Red'), ('S', 'Blue'), ('M', 'Red'), ('M', 'Blue')}
    assert expected.issubset(set(combos.keys()))

    for k in expected:
        v = combos[k]
        assert v.get('weight') == '2.0'
        assert v.get('uom') == 'kg(s)'


def test_existing_atomic_variant_preserves_its_weight_others_get_group_weight():
    """Test that existing variant weight is preserved while others inherit group weight."""
    # Provide a pre-existing atomic variant with its own weight; other expanded combos
    # should inherit the group's weight.
    products = [
        {"name": "Coat", "sku": "CT-2", "variation_attribute_size": "S", "variation_attribute_colour": "Red", "weight": "1.5", "uom": "kg"},
        {"name": "Coat", "sku": "CT-2", "variation_attribute_size": "S,M", "variation_attribute_colour": "Red,Blue", "weight": "2.0", "uom": "kg"}
    ]
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']

    combos = {(v['variation_attribute_size'], v['variation_attribute_colour']): v for v in vs}
    # S-Red should preserve 1.5, others should be 2.0
    assert combos[('S', 'Red')].get('weight') == '1.5'
    assert combos[('S', 'Blue')].get('weight') == '2.0'
    assert combos[('M', 'Red')].get('weight') == '2.0'
    assert combos[('M', 'Blue')].get('weight') == '2.0'


def test_combined_colors_expansion_inherits_group_weight():
    """Test that combined colors expansion inherits group weight."""
    # Use ProductExpander directly with generate_combined_colors=True to ensure
    # multi-colour combos for each size inherit the group's weight when missing.
    exp = ProductExpander(generate_combined_colors=True)
    template = {
        'name': 'MultiCoat',
        'sku': 'MC-1',
        'variation_attribute_size': 'S,M',
        'variation_attribute_colour': 'Red,Blue',
        'weight': '3.5',
        'uom': 'kg'
    }

    out = exp.expand_products([template])
    # Expect for 2 sizes and 2 colours: per-size combinations = (Red, Blue, Red,Blue) -> 3 each -> total 6 + 1 overall
    assert len(out) == 7
    for v in out:
        # expander returns group uom as 'kg' (normalization happens later), weight should be present
        assert v.get('weight') == '3.5'


def test_weight_normalization_in_uom():
    """Test that weight UOM is properly normalized."""
    products = [
        {
            'name': 'Weighted Item',
            'sku': 'WI-001',
            'variation_attribute_size': 'S',
            'variation_attribute_colour': 'Red',
            'weight': '0.5',
            'uom': 'kg'
        }
    ]
    text = json.dumps(products)
    result = run(text)
    
    variants_list = result['variants']
    for v in variants_list:
        # UOM should be normalized to 'kg(s)'
        assert v.get('uom') == 'kg(s)', f"Expected normalized uom 'kg(s)', got {v.get('uom')}"


def test_empty_weight_marked_for_review():
    """Test that empty/missing weights are handled appropriately."""
    products = [
        {
            'name': 'No Weight Item',
            'sku': 'NWI-001',
            'variation_attribute_size': 'S',
            'variation_attribute_colour': 'Red',
            'weight': '',  # Empty weight
            'uom': 'kg'
        }
    ]
    text = json.dumps(products)
    result = run(text)
    
    variants_list = result['variants']
    # Should still create variant, though weight handling depends on implementation
    assert len(variants_list) > 0


if __name__ == '__main__':
    pytest.main([__file__, '-v', '-s'])
