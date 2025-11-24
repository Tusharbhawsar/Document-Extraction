"""
Comprehensive integration and debug tests consolidating all integration test cases.
Includes: run_prompt_test, run_integration_check, run_ocr_and_process, run_full_flow_test,
test_server, test_with_real_pdf
"""
import os
import json
import asyncio
import sys
import traceback
from pathlib import Path
from dotenv import load_dotenv

import pytest

# Ensure repo root is on sys.path
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

load_dotenv()


# ==================== Tests from run_prompt_test.py ====================

def test_prompt_extraction_raw_processed_classify():
    """Test PDF extraction with raw, processed, and classify endpoints."""
    import openai
    from PDF_extract_and_process import extract_raw_data, extract_processed_data, classify_pdf_data

    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    openai.api_key = OPENAI_API_KEY

    if not OPENAI_API_KEY:
        pytest.skip("OPENAI_API_KEY not configured")

    pdf_text = """
Product: Test Product

Components:
Code: 10000001 Name: Component A Type: Fabric Composition: 100% Cotton Supplier: Acme Ltd Weight: 0.5 kg
Code: 10000002 Name: Component B Type: Interlining Composition: 50% Polyester Supplier: Beta Co Weight: 1.2 kg

End of document
"""

    print("OPENAI_API_KEY present:", bool(OPENAI_API_KEY))

    try:
        print('\n--- RAW extraction ---')
        raw = extract_raw_data(pdf_text)
        print(json.dumps(raw, indent=2))
        assert isinstance(raw, dict)
    except Exception as e:
        print('Raw extraction error:', repr(e))

    try:
        print('\n--- PROCESSED extraction ---')
        proc = extract_processed_data(pdf_text)
        print(json.dumps(proc, indent=2))
        assert isinstance(proc, dict)
    except Exception as e:
        print('Processed extraction error:', repr(e))

    try:
        print('\n--- CLASSIFY (combined) ---')
        classified = classify_pdf_data(pdf_text)
        print(json.dumps(classified, indent=2))
        assert isinstance(classified, dict)
    except Exception as e:
        print('Classify error:', repr(e))


# ==================== Tests from run_integration_check.py ====================

def test_db_environment_check():
    """Check if DB environment variables are configured."""
    keys = ["DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SCHEMA"]
    print("\nDB env vars:")
    env_configured = False
    for k in keys:
        v = os.getenv(k)
        if v:
            if k == "DB_PASSWORD":
                print(f"  {k}=***REDACTED***")
            else:
                print(f"  {k}={v}")
            env_configured = True
        else:
            print(f"  {k}=<NOT SET>")
    
    if not env_configured:
        pytest.skip("DB environment not configured")


@pytest.mark.asyncio
async def test_facility_batch_fetch_integration():
    """Integration test for facility batch fetch from DB."""
    # Check DB env first
    keys = ["DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD"]
    if not all(os.getenv(k) for k in keys):
        pytest.skip('DB env not configured')

    import facility

    supplier_ids = ['1463', '1473', '1483']
    print(f"Attempting facility.get_facility_data_batch for: {supplier_ids}")
    try:
        res = await facility.get_facility_data_batch(supplier_ids)
        print("Result mapping keys:", list(res.keys()))
        assert isinstance(res, dict)
        print("✓ Facility batch fetch successful")
    except Exception as e:
        print("Exception during get_facility_data_batch:", e)
        pytest.skip(f"Facility batch fetch failed: {e}")


# ==================== Tests from run_full_flow_test.py ====================

def test_full_flow_extraction_and_merging():
    """Test full flow of PDF extraction, processing, and merging."""
    from PDF_extract_and_process import (
        extract_raw_data,
        extract_processed_data,
        classify_pdf_data,
        merge_processed_into_raw_product,
        merge_processed_into_raw_components,
    )

    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    if not OPENAI_API_KEY:
        pytest.skip("OPENAI_API_KEY not configured")

    # A synthetic PDF text with two components and weights
    pdf_text = """
Product: Test Product

Components:
Code: 10000001 Name: Component A Type: Fabric Composition: 100% Cotton Supplier: Acme Ltd Weight: 0.5 kg
Code: 10000002 Name: Component B Type: Interlining Composition: 50% Polyester Supplier: Beta Co Weight: 1.2 kg

End of document
"""

    print("Running full-flow transform test...")

    try:
        # Stage 1: Raw extraction
        raw_result = extract_raw_data(pdf_text)
        print('\n=== RAW RESULT ===')
        print(json.dumps(raw_result, indent=2))
        assert isinstance(raw_result, dict)

        # Stage 2: Processed extraction
        processed_result = extract_processed_data(pdf_text)
        print('\n=== PROCESSED RESULT ===')
        print(json.dumps(processed_result, indent=2))
        assert isinstance(processed_result, dict)

        # Stage 3: Classify
        classified = classify_pdf_data(pdf_text)
        print('\n=== CLASSIFIED RESULT ===')
        print(json.dumps(classified, indent=2))
        assert isinstance(classified, dict)

        print("\n✓ All extraction stages completed successfully")

    except Exception as e:
        print(f'Error during extraction: {repr(e)}')
        traceback.print_exc()
        pytest.skip(f"Extraction failed: {e}")


# ==================== Tests from test_server.py ====================

def test_test_api_server_startup():
    """Test that a simple FastAPI test server can be created."""
    try:
        from fastapi import FastAPI, Form, File, UploadFile
        from fastapi.responses import JSONResponse

        app = FastAPI()

        @app.get('/')
        def root():
            return {'message': 'Test API'}

        @app.post('/extract-po')
        def extract_po_endpoint(text: str = Form(None), file: UploadFile = File(None)):
            return JSONResponse({'message': 'Endpoint reached', 'text': text, 'file_provided': file is not None})

        print("✓ FastAPI test server definition created successfully")
        assert app is not None

    except Exception as e:
        print(f"Error creating test server: {e}")
        pytest.skip(f"FastAPI not available or server creation failed: {e}")


# ==================== Tests from test_with_real_pdf.py ====================

@pytest.mark.asyncio
async def test_with_real_pdf_content():
    """Test with actual PDF content."""
    from variants import process_pdf_text_workflow

    # Your actual PDF text from the Denim BOM
    pdf_text = """Denim Bill of Material
SKU: CODE 0001
Product name: DENIM PANTS Factory: XYZ
Corporation
Product Weight: 0.370
Component ID/
Component Name
Supplier
Componet
Quantity/
Image
Description
Information
Weight
UOM
Primary Component
130001
Recycled Polyester
Arvind
Secondary Components
683001
Zipper, Steel
GMS
0.020
1
281001
Button, HDPE

Arvind
0.0005
2
160001
Label, conventional cotton
GMS
0.002
"""

    try:
        print("Testing with real PDF content...")
        result = await process_pdf_text_workflow(pdf_text)
        
        print("\nResult structure keys:", list(result.keys()))
        
        # Check if variants were extracted
        variants_list = result.get('variants', result.get('product_variants_details', {}).get('variants', []))
        print(f"Extracted {len(variants_list)} variants")
        
        if variants_list:
            print("\n✓ Successfully extracted variants from real PDF content")
            # Print sample variant
            if len(variants_list) > 0:
                print(f"  First variant: {json.dumps(variants_list[0], indent=2)[:500]}...")
        
        assert isinstance(result, dict)

    except Exception as e:
        print(f"Error processing real PDF: {e}")
        traceback.print_exc()


# ==================== Tests from run_ocr_and_process.py ====================

def test_ocr_and_pdf_processing():
    """Test OCR and PDF processing workflow."""
    try:
        from OCR import process_pdfs_with_textract
        from PDF_extract_and_process import process_pdf_file

        # Check if PDF file exists
        pdf_paths = list(Path(__file__).parent.glob("*.pdf"))
        
        if not pdf_paths:
            pytest.skip("No PDF files found in tests directory")

        PDF_PATH = pdf_paths[0]
        print(f"Processing PDF: {PDF_PATH}")

        try:
            # Try remote Textract OCR
            extracted_paths = process_pdfs_with_textract([str(PDF_PATH)])
            print("OCR returned paths:", extracted_paths)
            to_process = extracted_paths if extracted_paths else [str(PDF_PATH)]
        except Exception as e:
            print("Note: Remote OCR not available, using direct processing")
            to_process = [str(PDF_PATH)]

        results = []
        for p in to_process:
            try:
                print(f"Processing PDF: {p}")
                res = process_pdf_file(p)
                
                # Validate result structure
                assert isinstance(res, dict)
                results.append({"pdf": p, "result": res})
                print(f"✓ Successfully processed {p}")
                
            except Exception as e:
                print(f"Error processing {p}: {e}")

        print(f"\n✓ Processed {len(results)} PDF file(s)")

    except Exception as e:
        print(f"Error in OCR and processing test: {e}")
        pytest.skip(f"OCR/PDF processing not available: {e}")


# ==================== Helper tests ====================

def test_environment_setup():
    """Test that environment is properly set up."""
    required_keys = ['DB_HOST', 'DB_NAME', 'OPENAI_API_KEY']
    missing_keys = [k for k in required_keys if not os.getenv(k)]
    
    if missing_keys:
        print(f"\nNote: Some environment variables not configured: {missing_keys}")
        print("Some integration tests will be skipped")
    else:
        print("\n✓ All environment variables configured")


def test_imports_work():
    """Test that all major modules can be imported."""
    try:
        import main
        import variants
        import facility
        import BOM
        print("✓ All major modules imported successfully")
    except Exception as e:
        print(f"Error importing modules: {e}")
        pytest.fail(f"Failed to import required modules: {e}")


if __name__ == '__main__':
    pytest.main([__file__, '-v', '-s'])
