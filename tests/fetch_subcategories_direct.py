"""
Direct API test - Fetch subcategories with hardcoded headers
Instructions:
1. Replace the TOKEN values below with actual values from your browser's Network tab
2. Run: python fetch_subcategories_direct.py
3. The script will save subcategories to subcategories_output.json
"""

import requests
import json
import os
from dotenv import load_dotenv

load_dotenv()

PRODUCT_DOMAIN = os.getenv("PRODUCT_DOMAIN", "https://api-dev.greenstory.ca")
CATEGORY_API = f"{PRODUCT_DOMAIN}/api/2023-03/product/category_data"

# ============ REPLACE THESE WITH ACTUAL VALUES FROM BROWSER ============
HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9,en-IN;q=0.8",
    "authorization": "Bearer eyJraWQiOiJrYldmemY5dHlYRUJqV2hkdHQxb2hHWk5KbnhoOWFJRVlZMnhQRTV0cTNVPSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIyZjFjNWYwOC1iNDIwLTRmNjQtOTEyZC03NzAzMGZiZTdiZGUiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFwcC1hZG1pbiIsImludGVybmFsXC9ncy1hZG1pbiIsImN1c3RvbWVyLXBvcnRhbFwvYWRtaW4iLCJsY2FcL2FuYWx5c3QiLCJncy1hcHAtYWRtaW5cL2dzLWFkbWluIiwiaW50ZXJuYWxcL2xjYSJdLCJpc3MiOiJodHRwczpcL1wvY29nbml0by1pZHAuYXAtc291dGgtMS5hbWF6b25hd3MuY29tXC9hcC1zb3V0aC0xX1p6OEFOTmwzcCIsImNsaWVudF9pZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiI0ZDBhMmJjZC1hYjFjLTRkZjAtOGJiNS02ZWNmNjlhOGJmNTEiLCJ0b2tlbl91c2UiOiJhY2Nlc3MiLCJzY29wZSI6ImF3cy5jb2duaXRvLnNpZ25pbi51c2VyLmFkbWluIiwiYXV0aF90aW1lIjoxNzYxODM0MzE0LCJleHAiOjE3NjE5MjA3MTQsImlhdCI6MTc2MTgzNDMxNCwianRpIjoiZjljZDc1NzMtYmFkOC00ZThjLWI2OWUtYjVkZjc0ZjZkZjczIiwidXNlcm5hbWUiOiJzYXJ0aGFrLmRvc2hpQGdyZWVuc3RvcnkuaW8ifQ.v9AcZmt5IfLrbKghRS2WQHhh_0qeSgvO8M0h_3Wzk7scs2VcpS_oTjjF2wjxgliQBKZJz4zewGX0MxsGGh_4smk_Ln4WqY2b3xKD9q3WYWApvFBo1wVMqfFz7Q2clm5hpslWf-SFV8RDz9lBRklrhDT3rI_-LTuXIUbFYEuTBtuPtPmeZhVrnCnEaHJnb4m6Ud7p5l7EYXGYhNxt4K2mUH6hdQxweWOFt6bT-9jCXlqEmuGqr2Bv1u2OAdntplOGqdj-o-GtC_Nf9XQ3g0LFdj45flSfHnx3syPUj22nAp75_0JXVU1VvxbjUhtKY1gTwxA45x1xzODO_S7KHw6Bug",
    "gs-id-token": "eyJraWQiOiJaQVF3OFQ3cllKNjFoam5lVzZtVGFiaDZoQmJrc1psOGtoUmhnaXN4dTl3PSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIyZjFjNWYwOC1iNDIwLTRmNjQtOTEyZC03NzAzMGZiZTdiZGUiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFwcC1hZG1pbiIsImludGVybmFsXC9ncy1hZG1pbiIsImN1c3RvbWVyLXBvcnRhbFwvYWRtaW4iLCJsY2FcL2FuYWx5c3QiLCJncy1hcHAtYWRtaW5cL2dzLWFkbWluIiwiaW50ZXJuYWxcL2xjYSJdLCJlbWFpbF92ZXJpZmllZCI6dHJ1ZSwiaXNzIjoiaHR0cHM6XC9cL2NvZ25pdG8taWRwLmFwLXNvdXRoLTEuYW1hem9uYXdzLmNvbVwvYXAtc291dGgtMV9aejhBTk5sM3AiLCJjb2duaXRvOnVzZXJuYW1lIjoic2FydGhhay5kb3NoaUBncmVlbnN0b3J5LmlvIiwiY3VzdG9tOmNvbXBhbnlfaWQiOiIxMDMiLCJjdXN0b206Y29tcGFueSI6IkRlbW8gY29tcGFueSIsImF1ZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiI0ZDBhMmJjZC1hYjFjLTRkZjAtOGJiNS02ZWNmNjlhOGJmNTEiLCJ0b2tlbl91c2UiOiJpZCIsImF1dGhfdGltZSI6MTc2MTgzNDMxNCwiZXhwIjoxNzYxOTIwNzE0LCJpYXQiOjE3NjE4MzQzMTQsImVtYWlsIjoic2FydGhhay5kb3NoaUBncmVlbnN0b3J5LmlvIn0.eShdREq14K1_oy4cEAj3qiG0oQ0CxXI4Bn9GOtoNfVY-CjA9CUJplMNz6OmFbEGa4EWXLty7TWYPnc95jpzzjhbENAe41-e0z1pEy75Et0c1YCZOmuwnHMrSMTPIGry50HgMDndum436TkVJHFn6IiJ-gVz0_Ei6WNLPqJD3Hzjn9F0TvTSQfKssE75jfoB-V6LNhOIp5mWOop3iSxQXiWmmv3UgpEGhvV598WoNr8imyQFAyDW7YrPNkQdOmR-6qfFpBeysxk7yCuwmcMZT8nMnYVxnFlqxh967Zj_25D8lf2_QyWgFAOhHAI46-a28_6cBXXS1DdhdhwPosKotqA",
    "gs-refresh-token": "eyJjdHkiOiJKV1QiLCJlbmMiOiJBMjU2R0NNIiwiYWxnIjoiUlNBLU9BRVAifQ.XvYhufY338W7YiolXvQxoIx5sq9TXG9hWyZB9hih8Y4pceDyAvdrvtMyWDZpqPgo8nlVMVpfiWiKX9ha3528iH5xD35qUYIOiAqHxTxpOdYN2HLe0gPz83en9hNRt_-zboSw0IzQE6ft-ylL4GTc9nz02W5cx0M9aOZtb1IdFzR8KcmCYhf4Nv2avx-qDTZ2vlJwFkEqwUKE7wIiiRe-7qIDeWCH3qI-yxjzJKAxVQeB0p7XItFhqqGyR8o_dxVWFoOxgGE8QEqAtEROOG-hM1U7_3x-siRzmH8HGcbIgC6Z8Rqt5jq1FMiaJQ72cmmRGgsdfLcRvYPWUG3fD8L_qw.8-lsLry04dXyLuLd.saBJ52tk5D2NXLWHpf1qHpzEC4TGKuePcIWUFczGl7YvH_XOG3qGx4z9zTfFw6Xe-sY39X4ANiezSYVghTQQJcCcQbgxHd0PMsQgDcqyY1o0t-O39mKLS51CviL95v7Irrkccn1g0wqHC2L-H-Q3S95b_j32mAOJDfIfvPTwV3gpn303MB6OYpwLkhnl3GMbnU9tj4FCHOGtw5OULQ3uKuJaI3N1a5RXgYdqek8DprOXUBzAbXc79Idwer0CvdQiXHNRam2P54qjxV14mCh7x0xgJktnYF7GBPIFKaORYQnG942qpHYgeiTRmrlUpAxJ4YHfgq7KauRJLvI0L4E0ZICX5GK9mHTbQ8C_LtIiuNHMqFB2f3BdgwaloCJ-4V43AgKoqcadZJbpGd3Gtc-y3rPXxNrbIAV90qKXA-a1vdh_mu9athTYBjs3N3n6XESN1FZAdsJG92xL6-cidy-_gv_o3nJro_mQ38zwre-8-usQO__R1pnOIs4gwicwWIEfG-Rk5DZ4aE2PPg_x0oithhL3bzyqcrTcCIUfwQhzfhRzzkidp2OA0PDUqoVPva4JkjILfM4ncPqnb2ujBzzxuMTSxrLycBylop7Q4NSyFAdLEyp6B1CzDRSg4EEd7kMfBRQS9E9PL5n1Z9g_PGYu6r90F1lKc4GgmxJpidZh4UDSIW6Ao_-wVYNRInB_YX-jVPO7yCFxixIF0SkdmDSpRmilOLaDkRg7huPQpUAYfoaJ0p2EX2P4bMllNwjfKEx9jPw-KMj_Ddua7RU-rIYdLkc9AXEUsW7jpCfVMSb7uswkyZaARUZ-n57wwgDyHsX2mXqxGlmVAIhmMTmUpNdRXR9Lgtds_PX5pNdHcKEIASwbTXJD_XthDWf7gfD8o5M6IqBdSeAzHCHvb03I9aK71CwSUAcULQh0fP_oB2NW5PpCVbLNdn5xJK54_u0AS5hQgJaslUuStTtJ5QGwRxySHKD1lYuZnc85TjUMTDdxmaG2nDBF4RJZbrxmrYHxs5BvC6a91FOmmu6ecf_1vLS9R-H-ffdlHRSfuiY2V1_i8tdsR8UxzQO9YGOhc6ILwmmTf-RG8ncqGyO943XFeSjSCA6sEnp-BNFKfgCxTa-QERzXcQqEy2U2RkniXCxGV-ZNthdWMW6UgMZt1e0zg-dVzyoVV2OYX5uLUXCVjQtJCMtGvk26pmQSswNyTWWweFnPTs0-tm1o0f7vJ_PL0A1AywSXVDYTtnSQXmxDrCzjTmqVfeSN9PZ0gMiX_vllcjkJouk8nYG6ZIQ_ReNH8XFtzz0rEym1AZ4UcaqCw7hH-iKyhbM2KQ.a1Wldh5qS_OJss0k-Rkdcw",
    "origin": "https://app-dev.greenstory.ca",
    "referer": "https://app-dev.greenstory.ca/",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0",
    "content-type": "application/json"
}


def fetch_subcategories():
    """Fetch all subcategories from API"""
    try:
        print(f"🔄 Fetching from: {CATEGORY_API}")
        response = requests.get(CATEGORY_API, headers=HEADERS, timeout=10)
        response.raise_for_status()
        data = response.json()
        
        subcategories = data.get("data", {}).get("subcategory", [])
        print(f"✓ Successfully fetched {len(subcategories)} subcategories\n")
        
        return subcategories
    
    except requests.exceptions.RequestException as e:
        print(f"✗ Error: {e}\n")
        return None


def main():
    """Main execution"""
    print("="*100)
    print("FETCHING ALL SUBCATEGORIES FROM API")
    print("="*100 + "\n")
    
    subcategories = fetch_subcategories()
    
    if not subcategories:
        print("❌ Failed to fetch subcategories")
        return
    
    # Sort by name
    sorted_subs = sorted(subcategories, key=lambda x: x.get("name", ""))
    
    print("📋 ALL SUBCATEGORIES (ID | Name):")
    print("-" * 100)
    for i, sub in enumerate(sorted_subs, 1):
        print(f"{i:3d}. [{sub.get('subcategory_id'):3d}] {sub.get('name')}")
    
    # Get names for prompt
    subcategory_names = [sub.get("name", "") for sub in sorted_subs if sub.get("name")]
    
    print("\n" + "="*100)
    print("📝 COPY THIS FOR YOUR PROMPT - Subcategory List:")
    print("="*100 + "\n")
    
    # Format as comma-separated for the prompt
    prompt_list = ", ".join(subcategory_names)
    print(prompt_list)
    
    # Save to file
    output = {
        "total": len(subcategories),
        "subcategories": subcategory_names,
        "prompt_format": prompt_list,
        "raw_api_response": subcategories
    }
    
    with open("subcategories_output.json", "w") as f:
        json.dump(output, f, indent=2)
    
    print(f"\n\n✓ Saved to: subcategories_output.json")
    print(f"✓ Total subcategories: {len(subcategory_names)}")


if __name__ == "__main__":
    main()
