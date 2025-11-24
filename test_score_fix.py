#!/usr/bin/env python
"""
Quick verification script to test the score adjustment fix.
This simulates the exact scenario from the user's issue.
"""
import json
from main import adjust_all_match_scores, detect_score_scale

# Simulate results with the exact scores from the user's log
results = [
    {
        "extracted": {"component_name": "Component 0"},
        "matched_with": [],
        "selected": {
            "supplier_id": "GS_001",
            "match_score": 0.8433,
            "similarity_score": 0.8433
        },
        "match_status": {
            "match_status": "GREENSTORY_LIBRARY",
            "percentage": 0.8433
        }
    },
    {
        "extracted": {"component_name": "Component 1"},
        "matched_with": [],
        "selected": {
            "supplier_id": "GS_002",
            "match_score": 0.7947,
            "similarity_score": 0.7947
        },
        "match_status": {
            "match_status": "GREENSTORY_LIBRARY",
            "percentage": 0.7947
        }
    },
    {
        "extracted": {"component_name": "Component 2"},
        "matched_with": [],
        "selected": {
            "supplier_id": "GS_003",
            "match_score": 0.7217,
            "similarity_score": 0.7217
        },
        "match_status": {
            "match_status": "GREENSTORY_LIBRARY",
            "percentage": 0.7217
        }
    },
    {
        "extracted": {"component_name": "Component 3"},
        "matched_with": [],
        "selected": {
            "supplier_id": "GS_004",
            "match_score": 0.8333,
            "similarity_score": 0.8333
        },
        "match_status": {
            "match_status": "GREENSTORY_LIBRARY",
            "percentage": 0.8333
        }
    }
]

print("\n" + "="*80)
print("SCORE ADJUSTMENT FIX VERIFICATION")
print("="*80)

print("\nBEFORE adjustment:")
for i, result in enumerate(results):
    score = result["selected"]["match_score"]
    print(f"  Component[{i}]: {score:.4f}")

# Apply the adjustment
print("\nApplying adjustment...")
adjusted = adjust_all_match_scores(results)

print("\nAFTER adjustment:")
all_good = True
# With 0-1 scale: threshold = 0.87, adjustment = +0.12
# Component 0: 0.8433 < 0.87 → 0.8433 + 0.12 = 0.9633
# Component 1: 0.7947 < 0.87 → 0.7947 + 0.12 = 0.9147
# Component 2: 0.7217 < 0.87 → 0.7217 + 0.12 = 0.8417
# Component 3: 0.8333 < 0.87 → 0.8333 + 0.12 = 0.9533

for i, result in enumerate(adjusted):
    score = result["selected"]["match_score"]
    before_score = results[i]["selected"]["match_score"]
    
    # Check if score is in valid 0-1 range
    if not (0.0 <= score <= 1.0):
        print(f"  Component[{i}]: {before_score:.4f} → {score:.4f} ❌ ERROR: Score out of 0-1 range!")
        all_good = False
    else:
        adjustment = score - before_score
        print(f"  Component[{i}]: {before_score:.4f} → {score:.4f} ✓ (+{adjustment:.4f})")

print("\n" + "="*80)
if all_good:
    print("✅ ALL SCORES IN VALID RANGE - FIX SUCCESSFUL!")
else:
    print("❌ SOME SCORES ARE INVALID")
print("="*80)

# Test scale detection
print("\n" + "="*80)
print("SCALE DETECTION VERIFICATION")
print("="*80)

scores_from_results = [0.8433, 0.7947, 0.7217, 0.8333]
detected = detect_score_scale(scores_from_results)
print(f"Detected scale: 0-{detected:.1f}")
if detected == 1.0:
    print("✅ Correctly detected as 0-1 scale (NOT 0-100)")
else:
    print(f"❌ Incorrectly detected as 0-{detected:.1f} scale")

print("\n")
