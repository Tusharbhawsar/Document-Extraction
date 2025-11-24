import tempfile
import requests
import json
import time
from typing import Dict, Any, Optional, List
import os

# API_ENDPOINT = "https://eh4k4nt7bj.execute-api.ap-south-1.amazonaws.com/default/textextract"
API_ENDPOINT = os.getenv("TEXT_EXTRACT_API_ENDPOINT")

DEFAULT_TIMEOUT = 30  # seconds


# --- helpers ---------------------------------------------------------------

def _unwrap_json(resp_json: Any) -> Dict[str, Any]:
    """
    Normalize Lambda / API Gateway responses to a plain dict:
    - If the value is a JSON string, parse it.
    - If it contains a 'body' field (Lambda proxy), parse and return that.
    - Otherwise return the dict as-is (or {} if not a dict).
    """
    # If server returned a JSON string
    if isinstance(resp_json, str):
        try:
            resp_json = json.loads(resp_json)
        except Exception:
            return {}

    if isinstance(resp_json, dict) and "body" in resp_json:
        body = resp_json["body"]
        if isinstance(body, str):
            try:
                return json.loads(body)
            except Exception:
                return {}
        return body if isinstance(body, dict) else {}

    return resp_json if isinstance(resp_json, dict) else {}


# --- API calls -------------------------------------------------------------

def get_presigned_url() -> Optional[Dict[str, str]]:
    try:
        response = requests.post(
            API_ENDPOINT,
            headers={"Content-Type": "application/json"},
            json={"action": "generate_presigned_url"},
            timeout=DEFAULT_TIMEOUT,
        )
        response.raise_for_status()
        body = _unwrap_json(response.json())
        upload_url = body.get("presigned_url")
        file_key = body.get("file_key")
        if upload_url and file_key:
            return {"upload_url": upload_url, "file_key": file_key}
        print(" Error: presigned_url or file_key missing in response.")
        return None
    except requests.exceptions.RequestException as e:
        print(f" Error fetching presigned URL: {e}")
        return None


def upload_file_to_presigned_url(presigned_url: str, file_path: str) -> bool:
    try:
        with open(file_path, "rb") as file_data:
            resp = requests.put(
                presigned_url,
                data=file_data,
                headers={"Content-Type": "application/pdf"},
                timeout=DEFAULT_TIMEOUT,
            )
        if resp.status_code == 200:
            print(f" Uploaded: {file_path}")
            return True
        print(f" Upload failed ({file_path}). Status: {resp.status_code}, Response: {resp.text}")
        return False
    except Exception as e:
        print(f" Error uploading file {file_path}: {e}")
        return False


def start_textract(file_key: str) -> Optional[str]:
    try:
        payload = {"action": "start_textract", "file_key": file_key}
        response = requests.post(
            API_ENDPOINT,
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=DEFAULT_TIMEOUT,
        )
        response.raise_for_status()
        body = _unwrap_json(response.json())
        job_id = body.get("job_id")
        if job_id:
            # print(" DEBUG:: Textract job started.")
            # print(f" DEBUG:: Finally got the JOB ID: {job_id}")
            return job_id
        print(" Error: job_id missing in start_textract response.")
        return None
    except requests.exceptions.RequestException as e:
        print(f" Error starting Textract: {e}")
        return None


def check_textract_status(job_id: str) -> Optional[Dict[str, Any]]:
    try:
        payload = {"action": "check_textract_status", "job_id": job_id}
        response = requests.post(
            API_ENDPOINT,
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=DEFAULT_TIMEOUT,
        )
        response.raise_for_status()
        print(" DEBUG:: Checked Textract status for job_id:", job_id)
        return _unwrap_json(response.json())
    except requests.exceptions.RequestException as e:
        print(f" Error checking Textract status: {e}")
        return None


def download_extracted_pdf(download_url: str, output_path: str) -> None:
    try:
        response = requests.get(download_url, stream=True, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        with open(output_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
        print(f" Extracted PDF saved: {output_path}")
    except Exception as e:
        print(f" Error downloading extracted PDF: {e}")


def wait_for_completion(job_id: str, poll_interval: int = 3, max_attempts: int = 50) -> Optional[Dict[str, Any]]:
    """Poll until job is completed/failed or max attempts reached. Returns normalized body dict."""
    for attempt in range(1, max_attempts + 1):
        status_resp = check_textract_status(job_id)
        print(" DEBUG:: Status response:", status_resp)
        if not status_resp:
            return None

        status = status_resp.get("status")
        print(f" Attempt {attempt}: Status = {status}")

        if status == "COMPLETED":
            print(" Processing completed.")
            return status_resp
        if status == "FAILED":
            print(" Processing failed.")
            return status_resp

        time.sleep(poll_interval)

    print(" Max attempts reached without completion.")
    return None


# --- Orchestration ---------------------------------------------------------

def process_pdfs_with_textract(file_paths: List[str]) -> List[str]:
    temp_pdf_paths: List[str] = []

    for file_path in file_paths:
        presigned = get_presigned_url()
        if not presigned:
            print(f"Failed to get presigned URL for {file_path}")
            continue

        if not upload_file_to_presigned_url(presigned["upload_url"], file_path):
            print(f"Failed to upload file: {file_path}")
            continue

        job_id = start_textract(presigned["file_key"])
        if not job_id:
            print(f"Failed to start Textract job for {file_path}")
            continue

        final_data = wait_for_completion(job_id)
        if final_data and final_data.get("download_url"):
            with tempfile.NamedTemporaryFile(delete=False, suffix="_Extracted.pdf") as tmp:
                download_extracted_pdf(final_data["download_url"], tmp.name)
                temp_pdf_paths.append(tmp.name)
            print(f" Temporary PDF saved at: {tmp.name}")
        else:
            print(f" No download URL for file: {file_path}")

    return temp_pdf_paths
