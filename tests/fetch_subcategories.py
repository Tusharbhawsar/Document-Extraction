"""
Test file to fetch all available subcategories from the API
and display them in a format suitable for the prompt
"""
import requests
import json
import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Get configuration from environment
PRODUCT_DOMAIN = os.getenv("PRODUCT_DOMAIN")
CATEGORY_API = f"{PRODUCT_DOMAIN}/api/2023-03/product/category_data"

# Headers from the user's request
HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9,en-IN;q=0.8",
    "authorization": os.getenv("BEARER_TOKEN", ""),  # Will be empty, need to pass manually
    "gs-id-token": os.getenv("GS_ID_TOKEN", ""),
    "gs-refresh-token": os.getenv("GS_REFRESH_TOKEN", ""),
    "origin": "https://app-dev.greenstory.ca",
    "referer": "https://app-dev.greenstory.ca/",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0",
    "content-type": "application/json"
}


def fetch_all_subcategories(headers=None):
    """
    Fetch all subcategories from the CATEGORY_API
    """
    if headers is None:
        headers = HEADERS
    
    print(f"Fetching from: {CATEGORY_API}")
    print(f"Using headers: {json.dumps({k: v[:20] + '...' if len(str(v)) > 20 else v for k, v in headers.items() if k != 'authorization'}, indent=2)}")
    
    try:
        response = requests.get(CATEGORY_API, headers=headers)
        response.raise_for_status()
        data = response.json()
        
        # Extract subcategories
        subcategories = data.get("data", {}).get("subcategory", [])
        
        print(f"\n✓ Successfully fetched {len(subcategories)} subcategories\n")
        
        return subcategories
    
    except requests.exceptions.RequestException as e:
        print(f"✗ Error fetching subcategories: {e}")
        return None


def format_subcategories_for_prompt(subcategories):
    """
    Format subcategories as a comma-separated list for the AI prompt
    """
    if not subcategories:
        return None
    
    # Sort alphabetically
    names = sorted([sub.get("name", "") for sub in subcategories if sub.get("name")])
    
    # Create comma-separated list
    formatted_list = ", ".join(names)
    
    return formatted_list, names


def main():
    """
    Main function to fetch and display subcategories
    """
    print("="*80)
    print("SUBCATEGORY FETCHER - Fetching all available subcategories from API")
    print("="*80)
    
    # Fetch subcategories
    subcategories = fetch_all_subcategories()
    
    if not subcategories:
        print("Failed to fetch subcategories. Please check your API credentials and network.")
        return
    
    # Display raw data
    print("Raw Subcategory Data:")
    print("-" * 80)
    for i, subcat in enumerate(subcategories, 1):
        print(f"{i}. ID: {subcat.get('subcategory_id'):<5} | Name: {subcat.get('name')}")
    
    print("\n" + "="*80)
    print("FORMATTED FOR PROMPT")
    print("="*80 + "\n")
    
    # Format for prompt
    formatted_list, sorted_names = format_subcategories_for_prompt(subcategories)
    
    # Display the list that should be used in the prompt
    print("Use this as the value for 'sub_category' in the prompt:\n")
    print(formatted_list)
    
    print("\n" + "="*80)
    print("PYTHON LIST FORMAT")
    print("="*80 + "\n")
    print("If you prefer a Python list:\n")
    print(json.dumps(sorted_names, indent=2))
    
    # Save to file
    output_file = "subcategories_output.json"
    output_data = {
        "total_count": len(subcategories),
        "subcategories": sorted_names,
        "formatted_for_prompt": formatted_list,
        "raw_data": subcategories
    }
    
    with open(output_file, "w") as f:
        json.dump(output_data, f, indent=2)
    
    print(f"\n✓ Output saved to: {output_file}")
    
    return sorted_names


if __name__ == "__main__":
    # To run this, you need to provide the actual headers
    # Either:
    # 1. Set environment variables: BEARER_TOKEN, GS_ID_TOKEN, GS_REFRESH_TOKEN
    # 2. Or modify the headers dict below with actual values from your browser
    
    print("\n⚠️  NOTE: You need to provide valid authentication headers.")
    print("   Copy the headers from your browser's request to the API.\n")
    
    # If you want to test with headers directly, uncomment and modify:
    # test_headers = {
    #     "accept": "application/json, text/plain, */*",
    #     "authorization": "Bearer YOUR_TOKEN_HERE",
    #     "gs-id-token": "YOUR_ID_TOKEN_HERE",
    #     "gs-refresh-token": "YOUR_REFRESH_TOKEN_HERE",
    #     "content-type": "application/json"
    # }
    # subcategories = main()
    
    subcategories = main()
