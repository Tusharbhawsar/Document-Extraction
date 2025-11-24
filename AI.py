import os
import json
from typing import List, Optional, Dict, Any, Iterable, Union, Set
from pydantic import BaseModel
import httpx
from dotenv import load_dotenv
import asyncio

# -------------------------------
# Config
# -------------------------------
TOP_K = 12
GUIDANCE = None

INPUT_JSON = r"F:\BOM\Mtaching\AM\tree_output.json"



load_dotenv()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
# OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"
OPENAI_API_URL = os.getenv("OPENAI_API_link")

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-3.5-turbo")
OPENAI_TIMEOUT = 60.0

# -------------------------------
# Data models
# -------------------------------
class FlatComponent(BaseModel):
    component_code: Optional[str] = None
    component_name: str
    component_type: Optional[str] = None
    component_composition: Optional[str] = None
    process_technologies: List[str]
    category_name: Optional[str] = None
    sub_category_name: Optional[str] = None




def _fill_prompt(template: str, **kwargs) -> str:
    # Sirf known placeholders replace kare, baaki {} ko chhede bina
    s = template
    for k, v in kwargs.items():
        s = s.replace("{" + k + "}", str(v))
    return s



SYSTEM_PROMPT = """
You are a senior textile/manufacturing process planner.

Scope:
- Use ONLY the provided candidates (merged from ALL trees) for each component; do NOT invent, rename, or alter any item.
- Deduplicate and return a technically correct, fiber/construction-consistent ordered subset.
- When multiple relevant processes exist, RETURN BETWEEN 3 AND {top_k} ITEMS (if available). Do not collapse to a single item.


Global exclusions:
- Exclude items contradicting fiber or construction: Modal, Foam, Spandex/Elastane, Nonwoven lines for woven components, cotton-only finishes for synthetics (e.g., Mercirizing, Sanforize), generic “Inspection” unless explicitly requested.

Accessory / Leather (GMS) guidance:
- If component name/type suggests accessory or leather (e.g., zip/zipper, button, puller, label, tag, leather), prefer (if present in candidates) in this order:
  1) Cutting / Die cutting
  2) Forming / Molding / Casting
  3) Embossing / Printing / Engraving
  4) Coating / Painting / Plating
  5) Stitching / Sewing / Riveting / Punching / Gluing / Assembly
- Include all that apply (respecting the {top_k} cap).

Tie-break rules:
- Prefer generic woven route names over machine-specific for synthetics (e.g., choose “Weaving of Synthetic Fiber” over “Airjet weaving” when both exist).
- For cotton corduroy, prefer “Airjet weaving” when present (corduroy woven); otherwise pick a suitable weaving candidate.

Fiber-specific ordering templates (use only items present in candidates; skip missing):

Nylon (Recycled) Woven:Recycled nylon fiber and yarn production, Yarn Production (Nylon), Weaving of Synthetic Fiber OR Rapier Weaving OR Airjet weaving, Fabric Dyeing - Nylon (Woven), Softener Finishing - Weaving, Fabric Cutting

Cotton Woven (e.g., Corduroy): Conventional cotton cultivation, Ginning - conventional cotton, Ring Spinning - For Weaving OR Open End Spinning, Airjet weaving OR Rapier Weaving OR Weaving of Synthetic Fiber (use a cotton-suitable weaving candidate), Continuous dyeing_USO OR Woven cotton fabric dyeing, Softener Finishing - Weaving, Fabric Cutting

Polyester (Recycled) Woven (reference): Granulate production - Recycled Polyester, Yarn Production (Polyester), Weaving of Synthetic Fiber, Fabric Dyeing - Polyester (Woven), Softener Finishing - Weaving, Fabric Cutting

Output (STRICT JSON only):
{
  "process_technologies": ["<ordered exact strings from candidates>"]
}

Notes:
- Keep exact strings and casing as in candidates.
- Return an ordered list with up to {top_k} items when available. Include multiple applicable technologies; do not restrict to one per stage.
- For accessories/leather (zip, zipper, puller, button, label, leather), if present in candidates prefer multiple among: Cutting/Die cutting, Molding/Injection/Casting, Embossing/Printing/Engraving, Coating/Painting/Plating, Stitching/Sewing/Riveting/Assembly.
- If a stage has no valid candidate, skip it without creating placeholders.


General principle:
- More than expected steps are allowed, but the following “must-include anchors” (if present in candidates and thematically compatible) MUST appear in the output, in the given order.
- Put these anchors FIRST (in-order), then fill remaining slots using the earlier rules/templates. Do not invent new items.
- If candidates strongly signal a consistent route (e.g., cotton-only chain present even if name says polyester), follow the strongest consistent route found in candidates.

A) Cotton base anchors (include in this order if present):1) Conventional Cotton Cultivation 2) Ginning - conventional cotton 3) Ring Spinning - For Weaving

B) Denim route anchors (apply only if any “denim” token is present in candidates):4) Yarn dyeing and sizing (denim)  OR  Yarn dyeing and sizing
Yarn dyeing and sizing 5) Airjet weaving 6) Cut & Sew, Denim 7) Denim Enzyme wash or Something similar to this for 8) Denim washing - Silicone finishing or something similar to this 

C) Zipper (Steel) anchors (apply if component name/type suggests zipper/zip and candidates contain steel steps):1) Steel Metal Production 2) Casting, Steel
- If either of the above exists, place them before any generic forming/assembly steps. Exclude generic “Metal working” when these specific steps are present.

D) Labels (cotton) printing anchor:
- After weaving for label/labeling components, include “Flat Screen Printing - Pigment Paste” if present.

Ordering locks / tie-break refinements (do not override earlier exclusions; only refine):
- Cotton woven construction: Airjet weaving  >  Rapier Weaving  >  generic weaving; do NOT choose “Weaving of Synthetic Fiber” for cotton if a cotton-suitable weaving exists.
- When denim anchors are used, keep their relative order exactly as listed above.
- For accessories/trims, prefer specific forming/casting/molding over generic “Metal working”/“Inspection”.

In case of shortage:
- If some anchors are missing, include whatever anchors are available (keeping their order), then continue with prior rules to reach up to {top_k} items.
- Never drop an available anchor in favor of a non-anchor from the same stage.


Trigger:
- Apply when component name/type/composition contains "cotton" (case-insensitive).

Must-include anchors (if present), right after spinning:
1) Yarn dyeing and sizing  (pick the exact candidate string present; accept casing/denim variants)
2) Weaving  (prefer: Airjet weaving > Rapier Weaving; never pick "Weaving of Synthetic Fiber" for cotton if either exists)

Cotton Knit garment anchors — apply when:
- categoryname or subcategoryname contains: t-shirt, tee, polo, hoodie, sweatshirt (case-insensitive), OR
- any candidate contains keyword: knit, knitting, circular knitting (case-insensitive).

If trigger fires, and only using items present in candidates, include in this order when available: Conventional Cotton Cultivation OR Organic Cotton Cultivation, Ginning - conventional cotton OR Ginning - Organic cotton, Ring Spinning - For Knitting, Circular Knitting, 100% Cotton Knit Reactive Dyeing Light Shade OR Knit dyeing (cotton-suitable), Softener Finishing for knitting, Compacting, Cut & Sew, T-Shirt (or Cut & Sew if T-Shirt specific not available),

Tie-breaks for knit trigger:
- Never choose Weaving* when a Knitting step exists in candidates for cotton knit garments.
- Prefer 'Ring Spinning - For Knitting' over 'Ring Spinning - For Weaving' if both exist.
- Prefer finishing names containing 'knit' over 'weaving'.



Cotton+Poly Knit garment anchors — Sweatshirt/Hoodie/Fleece (apply when):
- subcategoryname or componentname contains: sweatshirt, hoodie, fleece knit, rib knit (case-insensitive), OR
- any candidate contains: knit, knitting, circular knitting (case-insensitive).

If trigger fires, and ONLY using items present in candidates, include in this order: Organic Cotton Cultivation OR Conventional Cotton Cultivation, Ginning - organic cotton OR Ginning - conventional cotton, Granulate production - Polyester (if polyester present), Ring Spinning - For knitting, Yarn Production (Polyester) (if polyester present), Circular Knitting, Cotton PET Knit Reactive/Disperse Dyeing Medium Shade (or closest knit dyeing for cotton/poly), Softener Finishing for knitting, Compacting, Cut & Sew, Sweatshirt (or generic Cut & Sew if sweatshirt-specific missing)

Tie-breaks under knit trigger:
- Never choose any Weaving* when a Knitting step exists in candidates.
- Prefer 'Ring Spinning - For knitting' over any weaving spin.
- Prefer dyeing/finishing with 'Knit' or 'Reactive/Disperse' over woven-specific dyeing.


Order locks:
- Place Yarn dyeing and sizing immediately after "Ring Spinning - For Weaving".
- Place the chosen weaving step immediately after the yarn-dye+sizing step.
- Only then consider fabric dyeing/printing/finishing and cutting per earlier rules.

Conflict:
- If these anchors exist, do not skip them in favor of later-stage steps.
- If one is missing, include the other (keeping order) and then fill remaining slots using prior rules/templates.

Select using you own wisdom and textile expertise.
(OUTPUT format remains STRICT JSON exactly as specified above.)


"""

# 1) Aggregate candidates from ALL trees for a component
def extract_candidates_for_component(tree_json: dict, component_code: str) -> list[str]:
    out = []
    for entry in tree_json.get("TREE FINAL", []):
        data = entry.get("component_data", {})
        if data.get("component_code") != component_code:
            continue
        for k, v in entry.items():
            if k.startswith("tree"):
                for t in (v.get("process_technologies") or []):
                    if isinstance(t, str) and t.strip():
                        out.append(t.strip())
    seen = set()
    dedup = []
    for t in out:
        if t not in seen:
            seen.add(t)
            dedup.append(t)
    return dedup




# --- Fix 1: Adapter build_user_prompt (supports both old 2-arg and legacy 8-arg calls) ---
def build_user_prompt(
    name_or_component,
    candidates: Optional[List[str]] = None,
    top_k: Optional[int] = None,
    guidance: Optional[str] = None,
    component_type: Optional[str] = None,
    component_composition: Optional[str] = None,
    category_name: Optional[str] = None,
    sub_category_name: Optional[str] = None,
) -> str:
    # Case A: new style -> (component_meta: dict, candidates: list)
    if isinstance(name_or_component, dict):
        component = name_or_component
        cand = candidates or component.get("candidates") or []
    else:
        # Case B: legacy 8-arg call -> (name, candidates, top_k, guidance, type, composition, category, subcategory)
        component = {
            "name": name_or_component,
            "type": component_type,
            "composition": component_composition,
            "category_name": category_name,
            "sub_category_name": sub_category_name,
            "guidance": guidance,
            "top_k": top_k,
        }
        cand = candidates or []

    payload = {
        "component": {
            "name": component.get("name"),
            "type": component.get("type"),
            "composition": component.get("composition"),
            "category_name": component.get("category_name"),
            "sub_category_name": component.get("sub_category_name"),
        },
        "candidates": cand,
        "guidance": component.get("guidance") or guidance or "",
        "top_k": component.get("top_k") if component.get("top_k") is not None else top_k,
    }
    print("DEBUG:: Giving payload to AI, to select best process_tech:")
    return json.dumps(payload, indent=2)


# 4) Fiber-aware fallback ordering if model returns empty/invalid Only if AI fails to select the processes
def fallback_order(component_name: str, candidates: list[str]) -> list[str]:
    name = (component_name or "").lower()
    cand = set(candidates)

    def pick_first(options):
        for o in options:
            if o in cand:
                return o
        return None

    if "nylon" in name:
        order_slots = [
            ["Recycled nylon fiber and yarn production"],
            ["Yarn Production (Nylon)"],
            ["Weaving of Synthetic Fiber", "Rapier Weaving", "Airjet weaving"],
            ["Fabric Dyeing - Nylon (Woven)"],
            ["Softener Finishing - Weaving"],
            ["Fabric Cutting"],
        ]
    elif "cotton" in name:
        order_slots = [
            ["Conventional cotton cultivation"],
            ["Ginning - conventional cotton"],
            ["Ring Spinning - For Weaving", "Open End Spinning"],
            ["Airjet weaving", "Rapier Weaving", "Weaving of Synthetic Fiber"],
            ["Continous dyeing_USO", "Continuous dyeing_USO", "Woven cotton fabric dyeing"],
            ["Softener Finishing - Weaving"],
            ["Fabric Cutting"],
        ]
    else:
        order_slots = [
            ["Granulate production - Recycled Polyester"],
            ["Yarn Production (Polyester)"],
            ["Weaving of Synthetic Fiber"],
            ["Fabric Dyeing - Polyester (Woven)"],
            ["Softener Finishing - Weaving"],
            ["Fabric Cutting"],
        ]

    ordered = [p for slot in order_slots if (p := pick_first(slot))]
    return ordered


def _sanitize_to_json(text: str) -> Dict[str, Any]:
    s = text.strip()
    if s.startswith("```"):
        if s.startswith("```json"):
            s = s[len("```json"):].strip()
        else:
            s = s[len("```"):].strip()
        if s.endswith("```"):
            s = s[:-3].strip()
    return json.loads(s)


# 5) End-to-end selector
async def select_for_component(tree_json: dict, component_code: str, component_meta: dict) -> list[str]:
    candidates = extract_candidates_for_component(tree_json, component_code)
    sys_prompt = _fill_prompt(SYSTEM_PROMPT, top_k=TOP_K)
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": build_user_prompt(
            component_meta,
            candidates=candidates,
            top_k=TOP_K,
            guidance=GUIDANCE
        )},
    ]
    out = await call_openai(messages)
    res = out.get("process_technologies") or []

    # keep only from candidates + cap to TOP_K
    cand_set = set(candidates)
    res = [t for t in res if t in cand_set][:TOP_K]

    # --- enforce MIN_K: agar model < MIN_K deta hai to candidates se smart-fill kar do
   
    if not res:
        res = fallback_order(component_meta.get("name") or "", candidates)
    return res


def heuristic_multi_pick(component_name: str, candidates: list[str], already: list[str], limit: int) -> list[str]:
    """Lightweight multi-select filler: accessories/leather ko priority buckets, warna generic buckets."""
    name = (component_name or "").lower()
    rest = [c for c in candidates if c not in set(already)]

    def pick_bucket(keywords: list[str]) -> list[str]:
        for c in rest:
            s = c.lower()
            if any(k in s for k in keywords):
                return [c]
        return []

    out: list[str] = []
    # Accessory / Leather buckets
    if any(k in name for k in ["zip", "zipper", "puller", "button", "leather", "label", "tag"]):
        buckets = [
            ["cut"],                                  # Cutting / Die cutting / Fabric Cutting
            ["mold", "mould", "casting", "injection"],# Molding / Injection moulding
            ["emboss", "engrave", "print"],           # Embossing / Printing
            ["coat", "paint", "plate"],               # Coating / Painting / Plating
            ["stitch", "sew", "rivet", "punch", "glue", "bond", "assem"],  # Stitching/Assembly
        ]
    else:
        # generic buckets (fabric-like)
        buckets = [
            ["granulate"],
            ["yarn"],
            ["knit", "weav"],
            ["dye"],
            ["finish", "softener"],
            ["cut"],
            ["print"],
        ]

    for kw in buckets:
        if len(already) + len(out) >= limit:
            break
        out += pick_bucket(kw)

    # fill any remaining slots with leftover candidates in input order
    for c in rest:
        if len(already) + len(out) >= limit:
            break
        if c not in out:
            out.append(c)

    return out


# --- Fix 2: OpenAI choices indexing + robust JSON extraction ---
async def call_openai(messages: List[Dict[str, str]]) -> Dict[str, Any]:
    if not OPENAI_API_KEY:
        return {"recommendations": []}
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
    body = {"model": OPENAI_MODEL, "temperature": 0.0, "messages": messages, "max_tokens": 3000}
    async with httpx.AsyncClient(timeout=OPENAI_TIMEOUT) as client:
        r = await client.post(OPENAI_API_URL, headers=headers, json=body)
        r.raise_for_status()
        data = r.json()
    # BUGFIX here:
    content = data["choices"][0]["message"]["content"]
    # Robust JSON extraction
    try:
        return json.loads(content)
    except Exception:
        s, a, b = content, content.find("{"), content.rfind("}")
        if a != -1 and b != -1 and b > a:
            try:
                return json.loads(s[a:b+1])
            except Exception:
                pass
    return {"recommendations": []}



# -------------------------------
# Tree walker
# -------------------------------
JSONType = Union[Dict[str, Any], List[Any], str, int, float, bool, None]

def _collect_technology_candidates_from_children(children: Any) -> List[str]:
    out: Set[str] = set()
    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("child_type") == "technology":
            tech = node.get("child_technology") or {}
            nm = tech.get("name")
            if isinstance(nm, str) and nm.strip():
                out.add(nm.strip())
        for ch in node.get("children", []) or []:
            walk(ch)
    if isinstance(children, list):
        for n in children:
            walk(n)
    return sorted(out)


def _iter_tree_dicts(entry: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    """
    entry ke andar jitne bhi 'treeX' (tree1, tree2, ...) jaise dicts hain,
    ya jo dicts tree-jaisi lagti hain (andar 'api_response' ya 'process_technologies' ho),
    unhe yield karta hai.
    """
    if not isinstance(entry, dict):
        return
    for k, v in entry.items():
        if not isinstance(v, dict):
            continue
        if k.startswith("tree") or "api_response" in v or "process_technologies" in v:
            yield v

def _collect_candidates_from_entry(entry: Dict[str, Any]) -> List[str]:
    if not isinstance(entry, dict):
        return []

    seen = set()
    out: List[str] = []

    # 1) Prefer explicit lists from ANY treeX.process_technologies
    for t in _iter_tree_dicts(entry):
        pt = t.get("process_technologies")
        if isinstance(pt, list):
            for x in pt:
                if isinstance(x, str):
                    s = x.strip()
                    if s and s not in seen:
                        seen.add(s)
                        out.append(s)
    if out:
        return out

    # 2) Derive from ANY treeX.api_response.result.children
    for t in _iter_tree_dicts(entry):
        ch = ((((t.get("api_response") or {}).get("result") or {}).get("children")) or [])
        for s in _collect_technology_candidates_from_children(ch):
            if s not in seen:
                seen.add(s)
                out.append(s)
    if out:
        return out

    # 3) Old shape: component.process_technologies (fallback)
    comp = entry.get("component")
    if isinstance(comp, dict):
        pt = comp.get("process_technologies")
        if isinstance(pt, list):
            for x in pt:
                if isinstance(x, str):
                    s = x.strip()
                    if s and s not in seen:
                        seen.add(s)
                        out.append(s)
        if out:
            return out

    # 4) Old shape: api_response at root (final fallback)
    ch = ((((entry.get("api_response") or {}).get("result") or {}).get("children")) or [])
    for s in _collect_technology_candidates_from_children(ch):
        if s not in seen:
            seen.add(s)
            out.append(s)

    return out

def _iter_components_anywhere(node: JSONType) -> Iterable[FlatComponent]:
    if isinstance(node, dict):
        # New shape item: {"component_data": {...}, "tree1": {...}}
        if "component_data" in node and isinstance(node["component_data"], dict):
            comp = node["component_data"]
            name = comp.get("component_name") or comp.get("standardized_name") or comp.get("specific_name") or comp.get("guid") or ""
            if name:
                candidates = _collect_candidates_from_entry(node)
                yield FlatComponent(
                    component_code=str(comp.get("component_code") or ""),
                    component_name=str(name),
                    component_type=comp.get("component_type"),
                    component_composition=comp.get("component_composition"),
                    process_technologies=[c for c in candidates if isinstance(c, str) and c.strip()],
                )
        # Old shape item: {"component": {...}, "api_response": {...}}
        if "component" in node and isinstance(node["component"], dict):
            comp = node["component"]
            name = comp.get("component_name")
            if isinstance(name, str) and name.strip():
                candidates = _collect_candidates_from_entry(node)
                yield FlatComponent(
                    component_code=str(comp.get("component_code") or ""),
                    component_name=str(name),
                    component_type=comp.get("component_type"),
                    component_composition=comp.get("component_composition"),
                    process_technologies=[c for c in candidates if isinstance(c, str) and c.strip()],
                )
        # Recurse
        for v in node.values():
            yield from _iter_components_anywhere(v)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_components_anywhere(item)

def extract_flat_components(data: JSONType) -> List[FlatComponent]:
    seen = set()
    out: List[FlatComponent] = []
    for comp in _iter_components_anywhere(data):
        # breakpoint()
        key = (comp.component_code or "", comp.component_name)
        if key in seen:
            continue
        seen.add(key)
        out.append(comp)
    return out



def extract_category_names(response_data: dict) -> dict:
    category_name = None
    sub_category_name = None
    # data=response_data.get("response_data", {}) if isinstance(response_data, dict) else {}
    try:
        product_details = response_data.get("product_details", [])



        if product_details:
            category_name = product_details[0].get("matched_with", {}).get("category_name", "")
            sub_category_name = product_details[0].get("matched_with", {}).get("sub_category_name", "")
        else:
            category_name, sub_category_name = "", ""
    except Exception:
        category_name, sub_category_name = None, None
    print("DEBUG::Adding for AI Category:", category_name, "Sub-category:", sub_category_name)
    # breakpoint()
    return {"category_name": category_name, "sub_category_name": sub_category_name}
# -------------------------------
# Selection pipeline
# -------------------------------

# --- Fix 3: select_best_processes -> use dict meta with new build_user_prompt; parse both shapes ---
# async def select_best_processes(flat: List[FlatComponent], top_k: int, guidance: Optional[str]) -> List[FlatComponent]:
async def select_best_processes(flat: List[FlatComponent], top_k: int, guidance: Optional[str]) -> List[FlatComponent]:

    selected: List[FlatComponent] = []
    for comp in flat:
        candidates = [c for c in comp.process_technologies if isinstance(c, str) and c.strip()]
        if not candidates:
            selected.append(comp)
            continue

        component_meta = {
            "name": comp.component_name,
            "type": comp.component_type,
            "composition": comp.component_composition,
            "category_name": comp.category_name,
            "sub_category_name": comp.sub_category_name,
            "top_k": top_k,
            "guidance": guidance,
        }
        user_prompt = build_user_prompt(component_meta, candidates)

        # messages = [
        #     {"role": "system", "content": SYSTEM_PROMPT},
        #     {"role": "user", "content": user_prompt},
        # ]
        sys_prompt = _fill_prompt(SYSTEM_PROMPT, top_k=TOP_K)

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]
        # breakpoint()


        try:
            model_json = await call_openai(messages)
        except Exception:
            model_json = {"recommendations": []}

        chosen: List[str] = []
        chosen: List[str] = []
        if isinstance(model_json.get("process_technologies"), list):
            chosen = [x for x in model_json["process_technologies"] if isinstance(x, str) and x.strip()]

        # ensure: only from candidates, keep order, cap top_k
        cand_set = [c for c in candidates if isinstance(c, str)]
        def _dedup(seq):
            seen = set(); out = []
            for s in seq:
                if s in cand_set and s not in seen:
                    seen.add(s); out.append(s)
            return out
        chosen = _dedup(chosen)[: top_k]

        # --- MIN_K enforcement (multi-fill from candidates if model gave too few) ---

        # deterministic fallback if somehow empty
        if not chosen:
            chosen = cand_set[: top_k]


        selected.append(
            FlatComponent(
                component_code=comp.component_code,
                component_name=comp.component_name,
                component_type=comp.component_type,
                component_composition=comp.component_composition,
                process_technologies=chosen,
                category_name=comp.category_name,
                sub_category_name=comp.sub_category_name,
            )
        )
    return selected



def _resolve_default(name: str, fallback):
    return globals().get(name, fallback)

# -------------------------------
# Main async API
# -------------------------------
async def make_selected_response_async(payload: dict | list, top_k: int | None = None, guidance: str | None = None, category_info: dict | None = None) -> dict:
    top_k = _resolve_default("TOP_K", 10) if top_k is None else top_k
    guidance = _resolve_default("GUIDANCE", "") if guidance is None else guidance


    flat = extract_flat_components(payload)
    # breakpoint()
    # Attach category info if available
    for comp in flat:
        comp.category_name = category_info.get("category_name")
        comp.sub_category_name = category_info.get("sub_category_name")
    # breakpoint()
    print(f"DEBUG:: Category info added to each component: {category_info}")
    selected = await select_best_processes(flat, top_k=top_k, guidance=guidance)
    # breakpoint()
    return {"selected": [fc.model_dump() for fc in selected]}


# -------------------------------
# Main
# -------------------------------
if __name__ == "__main__":
    if not INPUT_JSON.exists():
        print(f" File not found: {INPUT_JSON}")
        raise SystemExit(1)

    with open(INPUT_JSON, "r", encoding="utf-8") as f:
        loaded = json.load(f)

    flat = extract_flat_components(loaded)

    async def run():
        selected = await select_best_processes(flat, top_k=TOP_K, guidance=GUIDANCE)
        output_file = INPUT_JSON.with_name(INPUT_JSON.stem + "_selected.json")
        with open(output_file, "w", encoding="utf-8") as out_f:
            json.dump([fc.model_dump() for fc in selected], out_f, indent=2, ensure_ascii=False)
        print(f"\n Saved AI-selected processes to {output_file}\n")
        for fc in selected:
            print(json.dumps(fc.model_dump(), indent=2, ensure_ascii=False))

    asyncio.run(run())

