"""
Comprehensive variants tests consolidating all variant-related test cases.
Includes: test_variants_combined_colors, test_variants_end_to_end, test_variants_expansion,
test_variants_preexpanded_combined_colours, test_variant_debug, test_variant_field_fallback,
test_variant_fix, debug_variant_test, debug_variants, _debug_run_variants
"""
import pytest
import json
import asyncio
import sys
import os
import logging

# Ensure repository root is on sys.path
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import variants
from variants import ProductExpander, process_pdf_text_workflow

logger = logging.getLogger(__name__)


# ==================== Tests from test_variants_combined_colors.py ====================

def test_multi_colour_combinations():
    """Test that multiple colours generate proper combinations."""
    exp = ProductExpander(generate_combined_colors=True)
    template = {
        'name': 'Combo Tee',
        'sku': 'CT-01',
        'variation_attribute_size': 'S',
        'variation_attribute_colour': 'Red,Blue,Green'
    }
    out = exp.expand_products([template])
    # For 1 size and 3 colours, combinations = 2^3 - 1 = 7
    assert len(out) == 7
    # ensure at least one combined colour (comma in attribute) exists
    assert any(',' in v['variation_attribute_colour'] for v in out)


# ==================== Tests from test_variants_end_to_end.py ====================

@pytest.mark.asyncio
async def test_variants_end_to_end_and_print(capsys):
    """End-to-end run with dummy inputs covering multiple flows and print final variants list.

    This test demonstrates the expected final output structure (variants array). It asserts
    on a few key invariants and prints the final JSON for manual inspection if needed.
    """
    # Mix of inputs: pre-expanded item with media, a summary that needs expansion,
    # and grouped products needing expansion
    preexpanded = {
        "id": "9001",
        "name": "Demo Tee",
        "sku": "DT-9001",
        "variation_attribute_size": "M",
        "variation_attribute_colour": "Green",
        "weight": "0.2",
        "uom": "kg",
        "media": [{"url": "https://example.com/img1.jpg", "type": "image"}]
    }

    summary = {
        "found_sizes": "S,L",
        "found_colours": "Red,Blue",
        "name": "Summary Shirt",
        "sku": "SS-100"
    }

    grouped = [
        {"name": "Group Pants", "sku": "GP-1", "variation_attribute_size": "30,32", "variation_attribute_colour": "Black", "weight": "0.5"},
        {"name": "Group Pants", "sku": "GP-1", "variation_attribute_size": "34", "variation_attribute_colour": "Black", "weight": "0.55"}
    ]

    combined = [preexpanded, summary, *grouped]
    text = json.dumps(combined)

    result = await process_pdf_text_workflow(text)
    variants_out = result.get('variants', [])

    # Basic invariants
    assert isinstance(variants_out, list)
    # preexpanded item should be present and preserve media
    pre = next((v for v in variants_out if v['id'] == '9001'), None)
    assert pre is not None
    assert 'media' in pre and isinstance(pre['media'], list)

    # Summary should expand to S/L x Red/Blue with combinations => 7 items (6 + overall)
    summary_items = [v for v in variants_out if v['name'] == 'Summary Shirt']
    assert len(summary_items) == 7

    # Grouped pants should expand to sizes 30,32,34 x Black => 3 items
    gp_items = [v for v in variants_out if v['name'] == 'Group Pants']
    assert len(gp_items) >= 3

    # Print final JSON for manual review (captured by pytest)
    print(json.dumps({'variants': variants_out}, indent=2, ensure_ascii=False))


# ==================== Tests from test_variants_expansion.py ====================

def run(text):
    """Helper function to run variant workflow."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(process_pdf_text_workflow(text, headers=None))
    finally:
        loop.close()


def test_preexpanded_variants_preserve_ids_and_fields():
    """Test that pre-expanded variants preserve ID and important fields."""
    # Pre-expanded list of variants should be accepted as-is (but normalized)
    input_variants = [
        {
            "id": "1234",
            "name": "T-Shirt",
            "sku": "TSH-100",
            "variation_attribute_size": "M",
            "variation_attribute_colour": "Red,Blue",
            "weight": "0.3",
            "uom": "kg"
        },
        {
            "id": "",
            "name": "T-Shirt",
            "sku": "TSH-100",
            "variation_attribute_size": "L",
            "variation_attribute_colour": "Red",
            "weight": "0.32",
            "uom": ""
        }
    ]

    text = json.dumps(input_variants)
    out = run(text)
    assert 'variants' in out
    vs = out['variants']
    # Should produce two variants
    assert len(vs) == 2

    # First variant preserves id and normalized uom
    v1 = next((v for v in vs if v['sku'].startswith('TSH-100') and v['id']=='1234'), None)
    assert v1 is not None
    assert v1['uom'] == 'kg(s)'

    # Second variant should get a generated id but preserve sku and weight
    v2 = next((v for v in vs if v['variation_attribute_size'] == 'L'), None)
    assert v2 is not None
    assert v2['id'] != ''
    assert v2['weight'] == '0.32'
    assert v2['uom'] == 'kg(s)'


def test_summary_with_found_sizes_and_colours_expands_and_updates_sku():
    """Test that summary objects expand and update SKU with size/colour."""
    # If AI returns a summary with found_sizes and found_colours, expansion should happen server-side
    summary = {
        "found_sizes": "S,M",
        "found_colours": "Red,Blue",
        "name": "Polo",
        "sku": "POL-001"
    }
    text = json.dumps(summary)
    out = run(text)
    vs = out['variants']
    # Expect S x Red, S x Blue, M x Red, M x Blue -> 4 combinations
    assert len(vs) == 4

    # Check SKUs updated to include size and colour
    skus = {v['sku'] for v in vs}
    assert any('S' in s and 'Red' in s for s in skus)
    assert any('M' in s and 'Blue' in s for s in skus)


def test_grouped_expand_products_fills_weight_uom_and_attributes():
    """Test that grouped products fill weight, uom, and attributes."""
    # Provide grouped products where some variants are missing weight/uom and sizes/colors are split across entries
    products = [
        {"name": "Dress", "sku": "DRS-1", "variation_attribute_size": "S,M", "variation_attribute_colour": "Red" , "weight": "0.5", "uom": "kg"},
        {"name": "Dress", "sku": "DRS-1", "variation_attribute_size": "L", "variation_attribute_colour": "Blue", "weight": "", "uom": ""}
    ]
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']

    # Expect combinations for S,M x Red and L x Blue -> 3 variants
    assert len(vs) >= 3

    # All variants should have uom filled
    for v in vs:
        assert v.get('uom') == 'kg(s)'
        # attributes should include colour/size when present
        attrs = {a['attribute_name']: a['attribute_value'] for a in v['attributes']}
        assert 'Colour' in attrs or 'Size' in attrs


def test_grouped_expand_assigns_group_weight_to_all_expanded_variants():
    """Test that group weight is assigned to expanded variants without weight."""
    # When a grouped product provides a singular weight, expanded atomic
    # variants that did not have their own weight should inherit the group's weight.
    products = [
        {"name": "Jacket", "sku": "JK-1", "variation_attribute_size": "S,M", "variation_attribute_colour": "Black", "weight": "1.2", "uom": "kg"},
        {"name": "Jacket", "sku": "JK-1", "variation_attribute_size": "L", "variation_attribute_colour": "Black", "weight": "", "uom": ""}
    ]
    text = json.dumps(products)
    out = run(text)
    vs = out['variants']

    # Find variants for sizes S, M and L
    sizes = {v['variation_attribute_size']: v for v in vs}
    # All expanded variants should have weight '1.2' and normalized uom
    for s in ('S', 'M', 'L'):
        assert s in sizes
        v = sizes[s]
        assert v.get('weight') == '1.2'
        assert v.get('uom') == 'kg(s)'


# ==================== Tests from test_variants_preexpanded_combined_colours.py ====================

def test_preexpanded_with_combined_colours_preserves_weight_and_uom():
    """Test that pre-expanded variants with combined colours preserve weight and uom."""
    # One variant contains combined colours in a single entry (e.g., "Red,Blue").
    # The pipeline should accept this pre-expanded list and preserve each
    # variant's weight and uom (normalizing uom to 'kg(s)').
    input_variants = [
        {
            "id": "a",
            "name": "Combo Tee",
            "sku": "CT-001",
            "variation_attribute_size": "M",
            "variation_attribute_colour": "Red,Blue",
            "weight": "0.3",
            "uom": "kg"
        },
        {
            "id": "",
            "name": "Combo Tee",
            "sku": "CT-001",
            "variation_attribute_size": "L",
            "variation_attribute_colour": "Green",
            "weight": "0.32",
            "uom": ""
        }
    ]

    text = json.dumps(input_variants)
    out = run(text)
    assert 'variants' in out
    vs = out['variants']
    # Expect two variants returned
    assert len(vs) == 2

    # Find the M-size variant with combined colours
    v_m = next((v for v in vs if v.get('id') == 'a' and v.get('variation_attribute_size') == 'M'), None)
    assert v_m is not None
    # weight/uom preserved and normalized
    assert v_m.get('weight') == '0.3'
    assert v_m.get('uom') == 'kg(s)'

    # Colour attribute should preserve the combined string
    attrs = {a['attribute_name']: a['attribute_value'] for a in v_m.get('attributes', [])}
    assert 'Colour' in attrs
    assert attrs['Colour'] == 'Red,Blue'


# ==================== Tests from test_variant_field_fallback.py ====================

def test_variant_fields_inherited_from_product_level():
    """Test that variant fields inherit from product level when empty."""
    # Simulates the actual response from the Denim BOM example where:
    # - Product has: name="DENIM PANTS", sku="AL2004", weight="0.370 kg"
    # - Variants returned are pre-expanded but have empty name/sku/weight
    extracted_data = [
        {
            "products": [
                {
                    "name": "DENIM PANTS",
                    "code": "AL2004",
                    "sku": "AL2004",
                    "weight": "0.370 kg",
                    "uom": "kg",
                    "variation_attribute_size": "S-L",
                    "variation_attribute_colour": "Deep Black, Deep Sea Green, Orange You Fancy",
                    "product_variants_details": {
                        "variants": [
                            {
                                "id": 0,
                                "name": "",  # Empty - should be filled
                                "sku": "",   # Empty - should be filled
                                "weight": "",  # Empty - should be filled
                                "uom": "kg(s)",
                                "variation_attribute_size": "L",
                                "variation_attribute_colour": "Deep Black"
                            },
                            {
                                "id": 1,
                                "name": "",  # Empty - should be filled
                                "sku": "",   # Empty - should be filled
                                "weight": "",  # Empty - should be filled
                                "uom": "kg(s)",
                                "variation_attribute_size": "M",
                                "variation_attribute_colour": "Deep Sea Green"
                            },
                            {
                                "id": 2,
                                "name": "",  # Empty - should be filled
                                "sku": "",   # Empty - should be filled
                                "weight": "",  # Empty - should be filled
                                "uom": "kg(s)",
                                "variation_attribute_size": "S",
                                "variation_attribute_colour": "Orange You Fancy"
                            }
                        ]
                    }
                }
            ]
        }
    ]
    
    text_input = json.dumps({"extracted_data": extracted_data})
    result = run(text_input)
    variants_list = result.get('product_variants_details', {}).get('variants', [])
    
    assert len(variants_list) >= 3, "Should have at least 3 variants"
    
    for i, variant in enumerate(variants_list[:3]):
        # Name should now be populated from product level
        assert variant.get('name') != '', f"Variant {i}: name should not be empty"
        assert 'DENIM PANTS' in str(variant.get('name')), f"Variant {i}: name should contain 'DENIM PANTS'"
        
        # SKU should now be populated from product level
        assert variant.get('sku') != '', f"Variant {i}: sku should not be empty"
        assert 'AL2004' in str(variant.get('sku')), f"Variant {i}: sku should contain 'AL2004'"
        
        # Weight should now be populated from product level
        assert variant.get('weight') != '', f"Variant {i}: weight should not be empty"


def test_variant_fields_with_ai_response_structure():
    """Test with actual nested structure from AI response."""
    ai_response_structure = [
        {
            "extracted": {
                "name": "DENIM PANTS",
                "code": "AL2004",
                "sku": "AL2004",
                "weight": "0.370 kg",
                "uom": "kg",
                "variation_attribute_size": "S,M,L",
                "variation_attribute_colour": "Deep Black, Deep Sea Green"
            },
            "product_variants_details": {
                "variants": [
                    {
                        "id": 0,
                        "name": "",
                        "sku": "",
                        "weight": "",
                        "variation_attribute_size": "S",
                        "variation_attribute_colour": "Deep Black"
                    },
                    {
                        "id": 1,
                        "name": "",
                        "sku": "",
                        "weight": "",
                        "variation_attribute_size": "S",
                        "variation_attribute_colour": "Deep Sea Green"
                    }
                ]
            }
        }
    ]
    
    text_input = json.dumps({"extracted_data": ai_response_structure})
    result = run(text_input)
    variants_list = result.get('product_variants_details', {}).get('variants', [])
    
    assert len(variants_list) >= 2
    
    for i, variant in enumerate(variants_list[:2]):
        # Fields should be populated from the extracted section
        assert variant.get('name') and 'DENIM PANTS' in str(variant.get('name'))
        assert variant.get('sku') and 'AL2004' in str(variant.get('sku'))
        assert variant.get('weight')


def test_variant_fields_not_overwritten_if_present():
    """Test that existing variant fields are not overwritten."""
    extracted_data = [
        {
            "products": [
                {
                    "name": "PARENT PRODUCT",
                    "sku": "PARENT-SKU",
                    "weight": "1.0",
                    "product_variants_details": {
                        "variants": [
                            {
                                "name": "VARIANT A",  # Already has name
                                "sku": "VARIANT-SKU-S-Red",  # Already has sku
                                "weight": "0.5",  # Already has weight
                                "variation_attribute_size": "S",
                                "variation_attribute_colour": "Red"
                            }
                        ]
                    }
                }
            ]
        }
    ]
    
    text_input = json.dumps({"extracted_data": extracted_data})
    result = run(text_input)
    variants_list = result.get('product_variants_details', {}).get('variants', [])
    
    assert len(variants_list) >= 1
    variant = variants_list[0]
    
    # Should keep the original values, not overwrite with parent
    assert variant.get('name') == 'VARIANT A'
    assert 'VARIANT-SKU' in str(variant.get('sku'))
    assert variant.get('weight') == '0.5'


# ==================== Tests from test_variant_fix.py ====================

async def test_preexpanded_variants_from_openai():
    """Test pre-expanded variants from OpenAI."""
    test_data_preexpanded = json.dumps([
        {
            "id": "1",
            "name": "ALL Unsx Tri Blend Pant",
            "code": "AL2004",
            "sku": "AL2004-S-Deep-Black",
            "weight": "0.37",
            "uom": "kg(s)",
            "variation_attribute_size": "S",
            "variation_attribute_colour": "Deep Black",
            "category": "apparels"
        },
        {
            "id": "2",
            "name": "ALL Unsx Tri Blend Pant",
            "code": "AL2004",
            "sku": "AL2004-M-Deep-Black",
            "weight": "0.38",
            "uom": "kg(s)",
            "variation_attribute_size": "M",
            "variation_attribute_colour": "Deep Black",
            "category": "apparels"
        },
        {
            "id": "3",
            "name": "ALL Unsx Tri Blend Pant",
            "code": "AL2004",
            "sku": "AL2004-S-Orange-You-Fancy",
            "weight": "0.37",
            "uom": "kg(s)",
            "variation_attribute_size": "S",
            "variation_attribute_colour": "Orange You Fancy",
            "category": "apparels"
        }
    ])
    
    result = await process_pdf_text_workflow(test_data_preexpanded)
    variants_list = result.get('product_variants_details', {}).get('variants', [])
    
    missing_name = sum(1 for v in variants_list if not v.get('name'))
    missing_sku = sum(1 for v in variants_list if not v.get('sku'))
    missing_weight = sum(1 for v in variants_list if not v.get('weight'))
    
    assert missing_name == 0, f"All variants should have names"
    assert missing_sku == 0, f"All variants should have skus"
    assert missing_weight == 0, f"All variants should have weights"


# ==================== Debug/Helper Tests ====================

def test_debug_grouped_products():
    """Debug test for grouped products expansion."""
    products = [
        {"name": "Dress", "sku": "DRS-1", "variation_attribute_size": "S,M", "variation_attribute_colour": "Red", "weight": "0.5", "uom": "kg"},
        {"name": "Dress", "sku": "DRS-1", "variation_attribute_size": "L", "variation_attribute_colour": "Blue", "weight": "", "uom": ""}
    ]
    text = json.dumps(products)

    result = run(text)
    assert 'variants' in result or 'product_variants_details' in result


def test_debug_preexpanded_demo():
    """Debug test with mixed input types."""
    preexpanded = {
        "id": "9001",
        "name": "Demo Tee",
        "sku": "DT-9001",
        "variation_attribute_size": "M",
        "variation_attribute_colour": "Green",
        "weight": "0.2",
        "uom": "kg",
        "media": [{"url": "https://example.com/img1.jpg", "type": "image"}]
    }

    summary = {
        "found_sizes": "S,L",
        "found_colours": "Red,Blue",
        "name": "Summary Shirt",
        "sku": "SS-100"
    }

    grouped = [
        {"name": "Group Pants", "sku": "GP-1", "variation_attribute_size": "30,32", "variation_attribute_colour": "Black", "weight": "0.5"},
        {"name": "Group Pants", "sku": "GP-1", "variation_attribute_size": "34", "variation_attribute_colour": "Black", "weight": "0.55"}
    ]

    combined = [preexpanded, summary, *grouped]
    result = run(json.dumps(combined))
    
    assert 'variants' in result or 'product_variants_details' in result


if __name__ == '__main__':
    pytest.main([__file__, '-v', '-s'])
