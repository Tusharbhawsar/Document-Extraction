import json
import re
from typing import Any, Dict, List, Optional, Tuple, Set

# -------------------------------
# Helper Functions (Module Level)
# -------------------------------


# Minimal normalizer for comparisons only (no semantic remaps)
def SAFE_NORM(s: Optional[str]) -> Optional[str]:
    if not isinstance(s, str):
        return None
    s = re.sub(r"^\s*\d+[.)]\s*", "", s)  # drop "1. " / "2) " prefixes
    s = re.sub(r"\s+", " ", s.strip().lower())  # trim + collapse spaces + lowercase
    s = s.replace("&", "and")  # purely typographic
    return s or None

# Optional alias map for typo variants only (no semantic changes)
ALIAS_MAP = {
    "air jet weaving": "airjet weaving",
    "air-jet weaving": "airjet weaving",
    "continuous dyeing_uso": "continous dyeing_uso",  # support both spellings
}

def CANON_NORM(s: Optional[str]) -> Optional[str]:
    n = SAFE_NORM(s)
    return ALIAS_MAP.get(n, n) if n else None


def extract_node_name(node: Dict[str, Any]) -> Optional[str]:
    tech = node.get("child_technology")
    if tech and isinstance(tech, dict):
        n = tech.get("name") or tech.get("guid")
        # nn = normalize_name(n)
        nn = SAFE_NORM(n)

        if nn:
            return nn
    stage = node.get("child_stage")
    if stage and isinstance(stage, dict):
        n = stage.get("standardized_name") or stage.get("specific_name") or stage.get("guid")
        # nn = normalize_name(n)
        nn = SAFE_NORM(n)

        if nn:
            return nn
    return None




# -------------------------------
# 1) Tree utilities (old + new shape)
# -------------------------------

def _iter_components_any_shape(all_responses):
    # Accept {'responses': [...]} or plain list
    seq = (all_responses.get("responses") if isinstance(all_responses, dict) else all_responses) or []
    for item in seq:
        if not isinstance(item, dict):
            continue
        comp = item.get("component") or item.get("component_data")
        if isinstance(comp, dict):
            yield comp, item

def unique_component_codes(all_responses):
    seen, codes = set(), []
    for comp, _ in _iter_components_any_shape(all_responses):
        code = comp.get("component_code")
        if code is None:
            continue
        scode = str(code)
        if scode not in seen:
            seen.add(scode)
            codes.append(scode)
    return codes

def component_name_map(all_responses):
    """
    Map component_code -> human friendly name.
    """
    name_by_code: Dict[str, str] = {}
    for comp, _ in _iter_components_any_shape(all_responses):
        code = comp.get("component_code")
        if code is None:
            continue
        scode = str(code)
        if scode in name_by_code:
            continue
        name = (
            comp.get("component_name")
            or comp.get("standardized_name")
            or comp.get("specific_name")
            or comp.get("guid")
        )
        if isinstance(name, str) and name.strip():
            name_by_code[scode] = name
    return name_by_code

def _get_matches_for_code(all_responses: Any, component_code: str) -> List[Dict[str, Any]]:
    seq = (all_responses.get("responses") if isinstance(all_responses, dict) else all_responses) or []
    out = []
    for e in seq:
        if not isinstance(e, dict):
            continue
        comp = e.get("component") or e.get("component_data") or {}
        code = comp.get("component_code")
        if code is None:
            continue
        if str(code).strip() == str(component_code).strip():
            out.append(e)
    return out

_TREE_KEY_RE = re.compile(r"^tree\d+$")

def _list_tree_keys(entry: Dict[str, Any]) -> List[str]:
    keys = []
    for k, v in entry.items():
        if isinstance(k, str) and _TREE_KEY_RE.match(k) and isinstance(v, dict):
            keys.append(k)
    return sorted(keys)

def _children_for_tree(entry: Dict[str, Any], tree_key: Optional[str]) -> List[Dict[str, Any]]:
    if tree_key and isinstance(entry.get(tree_key), dict):
        # New shape: entry[tree_key]["api_response"]["result"]["children"]
        return ((((entry[tree_key].get("api_response") or {}).get("result") or {}).get("children")) or []) or []
    # Old shape fallback: entry["api_response"]["result"]["children"]
    return ((((entry.get("api_response") or {}).get("result") or {}).get("children")) or []) or []

def _merge_children_for_tree(matches: List[Dict[str, Any]], tree_key: Optional[str]) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen: Set[Tuple[Optional[str], Optional[str]]] = set()
    for e in matches:
        for n in _children_for_tree(e, tree_key):
            key = (extract_node_name(n), n.get("child_type"))
            if key not in seen:
                seen.add(key)
                merged.append(n)
    return merged

def _ensure_api_result_children_container(base: Dict[str, Any]) -> Dict[str, Any]:
    api_resp = base.get("api_response")
    if not isinstance(api_resp, dict):
        api_resp = {}
    base["api_response"] = api_resp
    result = api_resp.get("result")
    if not isinstance(result, dict):
        result = {}
    api_resp["result"] = result
    if not isinstance(result.get("children"), list):
        result["children"] = []
    return base

def _allowed_index_for_code(proc_rows: List[Dict[str, Any]], code: str) -> Dict[str, int]:
    row = next((r for r in (proc_rows or []) if str(r.get("component_code")) == str(code)), None)
    if not row:
        return {}
    idx: Dict[str, int] = {}
    raw_list = row.get("process_technologies") or row.get("matched_processes") or []
    for i, raw in enumerate(raw_list):
        if not isinstance(raw, str):
            continue
        # norm = normalize_name(raw)
        norm = SAFE_NORM(raw)

        if norm:
            idx[norm] = i
    return idx

def _prune_children(children: List[Dict[str, Any]], allowed_idx: Dict[str, int]) -> List[Dict[str, Any]]:
    kept: List[Tuple[int, Dict[str, Any]]] = []
    for node in children or []:
        node_name = extract_node_name(node)
        pruned_kids = _prune_children(node.get("children", []), allowed_idx)
        is_allowed = node_name in allowed_idx
        if is_allowed or pruned_kids:
            node_copy = dict(node)
            node_copy["children"] = pruned_kids
            if is_allowed:
                order_key = allowed_idx[node_name]
            elif pruned_kids:
                child_keys = [
                    allowed_idx.get(extract_node_name(c))
                    for c in pruned_kids
                    if extract_node_name(c) in allowed_idx
                ]
                order_key = min(child_keys) if child_keys else 10**9
            else:
                order_key = 10**9
            kept.append((order_key, node_copy))
    kept.sort(key=lambda t: t[0])
    return [n for _, n in kept]


def extract_single_tree(all_responses: Any,
                        process_tech_rows: List[Dict[str, Any]],
                        component_code: str,
                        tree_key: Optional[str] = None) -> Dict[str, Any]:
    """
    Returns ONE pruned tree for given component_code.
    If tree_key is provided (e.g., 'tree1', 'tree2'), it uses that tree's children only.
    Supports old (no tree_key) and new shapes.
    """
    print(f"DEBUG:: Extracting tree for component_code: {component_code}")
    
    matches = _get_matches_for_code(all_responses, component_code)
    if not matches:
        raise ValueError(f"component_code '{component_code}' not found in all_responses.")

    # Deep copy the first match as base
    base = json.loads(json.dumps(matches[0]))  # Create a deep copy of the match to work with
    base = _ensure_api_result_children_container(base)  # Ensure the response has the expected structure

    # Merge children only for requested tree_key (or old shape if None)
    merged_children = _merge_children_for_tree(matches, tree_key)

    # Check merged_children for any dictionary issues before using it
    if not isinstance(merged_children, list):
        print(f"ERROR: Merged children is not a list! It is: {type(merged_children)}")
        return {}

    base["api_response"]["result"]["children"] = merged_children
    
    # Prune using allowed_idx from process_tech_rows
    allowed_idx = _allowed_index_for_code(process_tech_rows or [], component_code)
    children = base["api_response"]["result"].get("children") or []
    # pruned = _prune_children(children, allowed_idx)
    
    # if not pruned:
    #     defaults = [c for c in children if c.get("is_default")]
    #     pruned = defaults[:1] if defaults else children[:1]
    pruned = _prune_children(children, allowed_idx)

    if not pruned:
        if not allowed_idx:
            # if AI/requested list empty -> DO NOT prune; traverse full tree
            pruned = children
        else:
            defaults = [c for c in children if c.get("is_default")]
            pruned = defaults[:1] if defaults else children[:1]

    
    base["api_response"]["result"]["children"] = pruned
    
    return base


def find_process_technology_paths(one_tree: Dict[str, Any], technology_names: List[str]) -> Dict[str, Any]:
    """
    Return list of matches with parent-stage GUID path.
    Robust stage/technology detection + a fallback 'seed path' from tree metadata
    to avoid empty paths when technologies sit at the root.
    """
    # def _norm(s: Optional[str]) -> Optional[str]:
    #     if not s or not isinstance(s, str):
    #         return None
    #     # return normalize_name(s) or None
    #     return SAFE_NORM(s) or None

    # wanted = {_norm(n) for n in technology_names if _norm(n)}
    def _norm(s: Optional[str]) -> Optional[str]:
        if not s or not isinstance(s, str):
            return None
        # use canonical normalization so "air jet weaving" == "airjet weaving"
        return CANON_NORM(s) or None

    wanted = {_norm(n) for n in technology_names if _norm(n)}
    match_all = not bool(wanted)  # if no requested names, collect ALL technologies

    results: List[Dict[str, Any]] = []

    # ---- seed a fallback path from tree metadata (used when no stage ancestors) ----
    # seed_path: List[str] = []
    
    # for meta_key in ("templateChainNode_guid", "component_template_id","component_id", "extracted_guid", "process_id"):
    #     v = one_tree.get(meta_key)
    #     if isinstance(v, str) and v.strip():
    #         seed_path.append(v.strip())

    # seed_path: List[str] = []

    # # Prefer root stage guid if available
    # root_stage = (((one_tree.get("api_response") or {}).get("result") or {}).get("child_stage") or {})
    # root_guid = root_stage.get("guid")
    
    
    
    # seed_path: List[str] = []

    # root_stage = (((one_tree.get("api_response") or {}).get("result") or {}).get("child_stage") or {})
    # root_guid = (root_stage.get("guid") or "").strip()
    # pid = (one_tree.get("process_id") or "").strip()

    # if pid:
    #     seed_path.append(pid)
    # if root_guid and root_guid not in seed_path:
    #     seed_path.append(root_guid)

    # if isinstance(root_guid, str) and root_guid.strip():
    #     seed_path.append(root_guid.strip())
    # else:
    #     # fallback to process_id so root-level techs don't get empty path
    #     pid = one_tree.get("process_id")
    #     if isinstance(pid, str) and pid.strip():
    #         seed_path.append(pid.strip())
    seed_path: List[str] = []

    root_stage = (((one_tree.get("api_response") or {}).get("result") or {}).get("child_stage") or {})
    root_guid = (root_stage.get("guid") or "").strip()
    pid = (one_tree.get("process_id") or "").strip()

    # Always start with process_id when present
    if pid:
        seed_path.append(pid)
    # Then add root stage guid only if it's different from the last item
    if root_guid and (not seed_path or seed_path[-1] != root_guid):
        seed_path.append(root_guid)
      
    # Extract root children safely
    root_children = (((one_tree.get("api_response") or {}).get("result") or {}).get("children")) or []

    # FINAL traverse() for robust stage path + tech append
    def traverse(node: Dict[str, Any], path: List[str]) -> None:
        ctype_raw = node.get("child_type")
        ctype = ctype_raw.lower().strip() if isinstance(ctype_raw, str) else ""

        # ---- STAGE detection ----
        child_stage = node.get("child_stage")
        is_stage = bool(child_stage) or ("stage" in ctype and "tech" not in ctype)

        # collect stage guid from multiple possible locations
        stage_guid = None
        if isinstance(child_stage, dict):
            stage_guid = (
                child_stage.get("guid")
                or child_stage.get("id")
                or child_stage.get("uuid")
            )
        # also try some common node-level keys (fallbacks)
        stage_guid = stage_guid or node.get("stage_guid") or node.get("guid") or node.get("id") or node.get("uuid")

        # extend current path only when a stage node provides a guid
        # current_path = path
        # if is_stage and isinstance(stage_guid, str) and stage_guid.strip():
        #     current_path = path + [stage_guid.strip()]
        # extend current path only when a stage node provides a guid
        #Fix The Path Issue Duplication
        current_path = path
        if is_stage and isinstance(stage_guid, str) and stage_guid.strip():
            s = stage_guid.strip()
            # Avoid adding the same guid twice when seed_path already starts with the root stage guid
            if not (isinstance(path, list) and path and path[-1] == s):
                current_path = list(path) + [s]
            else:
                current_path = list(path)


        # ---- TECHNOLOGY detection ----
        child_tech = node.get("child_technology")
        is_tech = bool(child_tech) or ("tech" in ctype)

        if is_tech and isinstance(child_tech, dict):
            tech_name = (
                child_tech.get("name")
                or child_tech.get("guid")
                or child_tech.get("id")
                or child_tech.get("uuid")
            )
            norm_tech_name = _norm(tech_name)  # assumes _norm/CANON_NORM defined in outer scope

            # if norm_tech_name in wanted:
            if match_all or norm_tech_name in wanted:
                guid_val = (
                    child_tech.get("guid")
                    or child_tech.get("id")
                    or child_tech.get("uuid")
                )

                # --- Extract componentType info safely ---
                comp_type = child_tech.get("componentType", {}) or {}
                comp_type_id = str(comp_type.get("id", "")) if comp_type.get("id") is not None else ""
                comp_type_name = comp_type.get("name", "") or ""

                # --- Use component_template_id from one_tree instead of child_tech.guid ---
                comp_tpl_guid = str(one_tree.get("component_template_id", "")) if one_tree.get("component_template_id") else ""
                # breakpoint()
                #VB 
                
                comp_tpl_guid = str(
                    one_tree.get("component_template_id")
                    or one_tree.get("extracted_guid")
                    or ""
                ).strip()

                extras = one_tree.get("_extras_by_guid") or {}
                api_tpl = {}
                if comp_tpl_guid and isinstance(extras, dict):
                    api_tpl = ((extras.get(comp_tpl_guid) or {}).get("componenttemplate") or {})

                # Secondary: scan per-tree nodes for componenttemplate
                tree_tpl = {}
                if not api_tpl:
                    for k, v in (one_tree.items() if isinstance(one_tree, dict) else []):
                        if isinstance(k, str) and k.startswith("tree") and isinstance(v, dict):
                            cand = (v.get("componenttemplate") or {})
                            if isinstance(cand, dict):
                                c_guid = str(cand.get("guid") or cand.get("id") or "").strip()
                                if not comp_tpl_guid or c_guid == comp_tpl_guid:
                                    tree_tpl = cand
                                    break

                # Decide the source (for both name and type)
                src = api_tpl if api_tpl else (tree_tpl if tree_tpl else None)

                ct_obj = {}
                name_src = ""
                if isinstance(src, dict) and isinstance(src.get("componentType"), dict):
                    ct_obj = src.get("componentType") or {}
                    name_src = src.get("name") or ""
                elif isinstance(child_tech, dict) and isinstance(child_tech.get("componentType"), dict):
                    # Last fallback: pick both name and type from child_technology to keep them consistent
                    ct_obj = child_tech.get("componentType") or {}
                    name_src = child_tech.get("name") or ""
                else:
                    ct_obj = {}
                    name_src = (src.get("name") if isinstance(src, dict) else "") or ""

                component_type_final = {
                    "id": (str(ct_obj.get("id")) if ct_obj.get("id") is not None else ""),
                    "name": ct_obj.get("name") or ""
                }

                # --- NAME: FORCE API NAME IF AVAILABLE ---
                api_name = api_tpl.get("name") if isinstance(api_tpl, dict) else ""
                # If API name not available, optionally fallback to previous logic
                fallback_name = ""
                # e.g., your prior tree/child fallback:
                if not api_name:
                    # try tree componenttemplate name aligned with guid
                    for k, v in (one_tree.items() if isinstance(one_tree, dict) else []):
                        if isinstance(k, str) and k.startswith("tree") and isinstance(v, dict):
                            cand = (v.get("componenttemplate") or {})
                            if isinstance(cand, dict):
                                c_guid = str(cand.get("guid") or cand.get("id") or "").strip()
                                if not comp_tpl_guid or c_guid == comp_tpl_guid:
                                    fallback_name = cand.get("name") or ""
                                    break
                    # last fallback: child technology name
                    if not fallback_name and isinstance(child_tech, dict):
                        fallback_name = child_tech.get("name") or ""

                tpl_name_final = api_name or fallback_name
                
                component_template = {
                    "guid": comp_tpl_guid,
                    "name": tpl_name_final,
                    "componentType": component_type_final
                } if (comp_tpl_guid or name_src or any(component_type_final.values())) else None

                
                


    
                # breakpoint()
                    
                
                # --- Build final path list ---
                if isinstance(current_path, list) and current_path:
                    path_out = list(current_path)
                elif isinstance(seed_path, list) and seed_path:
                    path_out = list(seed_path)
                elif isinstance(guid_val, str) and guid_val.strip():
                    path_out = [guid_val.strip()]
                else:
                    path_out = []

                # --- Final append ---
                results.append({
                    "process_technology_id": guid_val,
                    "process_technology_name": tech_name,  # keep original tech name for readability
                    "process_technology_description": child_tech.get("description"),
                    "process_technology_path": path_out,
                    "process_technology_sequence_number": (
                        node.get("process_technology_sequence_number") or node.get("sequence_number")
                    ),
                    "componentTemplate": component_template
                })

        # recursive traversal
        for ch in (node.get("children") or []):
            traverse(ch, current_path)

    # Start traversal
    # for child in root_children:
    #     traverse(child, seed_path)






    for child in root_children:
        traverse(child, seed_path)  # start with seed so root-level techs get a non-empty path
    return {"process_technologies": results}

# --------------------------------------------
# 4) Normalize process_tech (AI output)
# --------------------------------------------

def _normalize_process_tech_rows(raw: Any) -> List[Dict[str, Any]]:
    """
    Accepts:
      - {"selected": [ {component_code, process_technologies: [...]}, ... ]}
      - {"matched_processes": [ {component_code, matched_processes: [...]}, ... ]}
      - [ {component_code, process_technologies: [...]}, ... ]
    Returns a list of rows with keys: component_code, process_technologies
    """
    if not raw:
        return []
    if isinstance(raw, dict):
        if isinstance(raw.get("selected"), list):
            rows = []
            for r in raw["selected"]:
                if isinstance(r, dict) and r.get("component_code"):
                    rows.append({
                        "component_code": str(r.get("component_code")),
                        "process_technologies": r.get("process_technologies") or []
                    })
            return rows
        if isinstance(raw.get("matched_processes"), list):
            rows = []
            for r in raw["matched_processes"]:
                if isinstance(r, dict) and r.get("component_code"):
                    rows.append({
                        "component_code": str(r.get("component_code")),
                        "process_technologies": r.get("matched_processes") or []
                    })
            return rows
        return []
    if isinstance(raw, list):
        return [
            {
                "component_code": str(r.get("component_code")),
                "process_technologies": r.get("process_technologies") or r.get("matched_processes") or []
            }
            for r in raw if isinstance(r, dict) and r.get("component_code")
        ]
    return []

def _inject_level_before_component_template(item: dict, level_val: int) -> dict:
    # rebuild with required key order so "level" comes just before "componentTemplate"
    return {
        "process_technology_id": item.get("process_technology_id"),
        "process_technology_name": item.get("process_technology_name"),
        "process_technology_description": item.get("process_technology_description"),
        "process_technology_path": item.get("process_technology_path") or [],
        "process_technology_sequence_number": item.get("process_technology_sequence_number"),
        "level": level_val,  # <-- exactly before componentTemplate
        "componentTemplate": item.get("componentTemplate") or {},
    }




def build_process_output(data: Dict[str, Any]) -> Dict[str, Any]:
    print("DEBUG:: Traverse_final => NOW Getting The path of process technologies on The basis of TREE and AI Data")
    #Function to Make process technology output in Sequence.
    # ---------------- helpers ----------------
    def _sort_by_seq(items):
        def _key(it):
            v = it.get("process_technology_sequence_number")
            # sort: numbers first (ascending), then Nones; use name as a stable tiebreaker
            return (
                v is None,
                v if isinstance(v, (int, float)) else 10**9,
                SAFE_NORM(it.get("process_technology_name") or ""),
            )
        return sorted(items or [], key=_key)

    def _dedupe_norm_preserve_order(seq: List[str]) -> List[str]:
        seen = set()
        out = []
        for s in (seq or []):
            if s and s not in seen:
                seen.add(s)
                out.append(s)
        return out

    def _dedupe_techs(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Remove duplicate technologies.
        Priority key: process_technology_id (if present); otherwise (normalized name, path).
        Keeps first occurrence to preserve upstream ordering.
        """
        seen = set()
        out = []
        for it in (items or []):
            pid = it.get("process_technology_id")
            name = SAFE_NORM(it.get("process_technology_name") or "")
            path = tuple(it.get("process_technology_path") or [])
            key = ("ID", pid) if pid else ("NAMEPATH", name, path)
            if key not in seen:
                seen.add(key)
                out.append(it)
        return out

    def _extract_extras_by_guid_from_matches(matches: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not matches:
            return {}
        comp = (matches[0].get("component") or matches[0].get("component_data") or {})
        chain = comp.get("template_chain") or {}
        extras = chain.get("extras_by_guid")
        if not extras:
            tries = chain.get("tries") or []
            if tries and isinstance(tries[0], dict):
                extras = tries[0].get("extras_by_guid")
        return extras or {}

    # --- FINAL: merge across trees with original-name preservation ---
    def _merge_found_across_trees(
        found_by_tree: Dict[str, List[Dict[str, Any]]],
        requested_names: List[str],
        norm_fn=lambda s: s.lower().strip() if isinstance(s, str) else s,
    ) -> List[Dict[str, Any]]:
        # Build map of normalized->original from AI-selected order (keep first occurrence)
        orig_by_norm: Dict[str, str] = {}
        req_norm: List[str] = []
        for name in (requested_names or []):
            if isinstance(name, str) and name.strip():
                n = norm_fn(name)
                if n:
                    req_norm.append(n)
                    orig_by_norm.setdefault(n, name)

        # Dedupe requested names to avoid repeated same-tech outputs
        req_norm = _dedupe_norm_preserve_order(req_norm)

        # First non-empty real match per normalized name (has id)
        first_hit: Dict[str, Dict[str, Any]] = {}
        for tree_key, items in (found_by_tree or {}).items():
            for it in (items or []):
                tech_name = it.get("process_technology_name")
                n = norm_fn(tech_name)
                if not n:
                    continue
                # accept only real matches with a non-null id
                if n not in first_hit and it.get("process_technology_id"):
                    enriched = dict(it)
                    enriched["found_in_tree"] = tree_key
                    first_hit[n] = enriched

        # Build final list in the AI order; placeholders keep the ORIGINAL AI string
        merged: List[Dict[str, Any]] = []
        for n in req_norm:
            if n in first_hit:
                merged.append(first_hit[n])
            else:
                merged.append({
                    "process_technology_id": None,
                    "process_technology_name": orig_by_norm.get(n, n),  # preserve original AI-selected name
                    "process_technology_description": None,
                    "process_technology_path": [],
                    "process_technology_sequence_number": None
                })

        # Safety: remove any accidental duplicates before returning
        return _dedupe_techs(merged)

    # ----------------------------
    # Input unpacking + normalization
    # ----------------------------
    all_responses = data.get("all_responses")
    raw_pt = data.get("process_tech")
    proc_rows = _normalize_process_tech_rows(raw_pt)

    if all_responses is None or proc_rows is None:
        raise ValueError("`data` must include 'all_responses' and 'process_tech'.")

    codes = list(unique_component_codes(all_responses))
    names = component_name_map(all_responses)

    results_by_component: Dict[str, Any] = {}
    errors_by_component: Dict[str, str] = {}

    # ----------------------------
    # Per-component processing
    # ----------------------------
    for code in codes:
        try:
            row = next((r for r in proc_rows if str(r.get("component_code")) == str(code)), None)
            if not row:
                raise ValueError(f"No processes found for component_code: {code}")

            process_technologies_to_find_raw = row.get("process_technologies", []) or []
            print(f"DEBUG:: Process technologies to find for {code}: {process_technologies_to_find_raw}")

            # normalized_to_find = [
            #     SAFE_NORM(p)
            #     for p in process_technologies_to_find_raw
            #     if isinstance(p, str) and p and not p.startswith("The process technologies applicable")
            # ]
            
            normalized_to_find = [
            CANON_NORM(p)
            for p in process_technologies_to_find_raw
            if isinstance(p, str) and p and not p.startswith("The process technologies applicable")
        ]

            
            # Dedupe requested names up front (order preserved)
            normalized_to_find = _dedupe_norm_preserve_order([p for p in normalized_to_find if p])
            print(f"DEBUG:: Normalized process technologies to find for {code}: {normalized_to_find}")

            matches = _get_matches_for_code(all_responses, code)
            extras_by_guid = _extract_extras_by_guid_from_matches(matches)

            tree_keys: List[str] = []
            for m in matches:
                for tk in _list_tree_keys(m):
                    if tk not in tree_keys:
                        tree_keys.append(tk)
            print(f"DEBUG:: Component {code} has tree keys: {tree_keys or '[legacy-single-tree]'}")

            comp_result: Dict[str, Any] = {
                "component_code": code,
                "component_name": names.get(code) if isinstance(names, dict) else None,
            }

  
            
            # # ------ multi-tree: compute per-tree then combine ------
            # if tree_keys:
            #     found_by_tree: Dict[str, List[Dict[str, Any]]] = {}

            #     for tk in tree_keys:
            #         print(f"DEBUG:: [{code}::{tk}] Extracting + pruning")

                    
            #         one_tree = extract_single_tree(all_responses, proc_rows, code, tree_key=tk)

            #         tree_meta = next((e.get(tk) for e in matches if isinstance(e.get(tk), dict)), {})
            #         tree_guid = str(
            #             tree_meta.get("component_template_id")
            #             or tree_meta.get("extracted_guid")
            #             or ((tree_meta.get("componenttemplate") or {}).get("guid"))
            #             or ""
            #         )
            #         if tree_guid:
            #             one_tree["component_template_id"] = tree_guid
            #         # NEW: inject extras_by_guid...
            #         one_tree["_extras_by_guid"] = extras_by_guid or {}
                    
            #         #For Correct PAth
            #         one_tree["_extras_by_guid"] = extras_by_guid or {}

            #         # >>> add this block <<<
            #         pid = ""
            #         if "tree_meta" in locals() and isinstance(tree_meta, dict):
            #             pid = str(
            #                 tree_meta.get("process_id")
            #                 or ((((tree_meta.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
            #                 or ""
            #             ).strip()
            #         if not pid:
            #             pid = str(
            #                 one_tree.get("process_id")
            #                 or ((((one_tree.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
            #                 or ""
            #             ).strip()
            #         if pid:
            #             one_tree["process_id"] = pid
            #         # <<< end add >>>

                    

                    
                    
            #         found = find_process_technology_paths(one_tree, normalized_to_find) or {}


            #         # Ensure tk is a valid hashable type (string, not a dictionary)
            #         if isinstance(tk, dict):  # If tk is a dictionary, convert it to a string (or use a suitable identifier)
            #             tk = str(tk)  # Convert dict to string or choose another unique identifier

            #         # NEW: derive tree-specific guid from original matches entry
            #         tree_meta = next((e.get(tk) for e in matches if isinstance(e.get(tk), dict)), {})  # from matches of this component
                    
            #         # Ensure tree_meta is not a dictionary before accessing its attributes
            #         if not isinstance(tree_meta, dict):
            #             raise ValueError(f"Expected a dictionary for tree_meta, but got: {type(tree_meta)}")

            #         tree_guid = str(
            #             tree_meta.get("component_template_id")
            #             or tree_meta.get("extracted_guid")
            #             or ((tree_meta.get("componenttemplate") or {}).get("guid"))
            #             or ""
            #         )
                    
            #         if tree_guid:
            #             one_tree["component_template_id"] = tree_guid
                    
            #          # NEW: inject extras_by_guid for template componentType/name fallback
            #         one_tree["_extras_by_guid"] = extras_by_guid or {}
            #         # >>> ADD THIS <<<
            #         pid = str(
            #             tree_meta.get("process_id")
            #             or ((((tree_meta.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
            #             or ""
            #         ).strip()
            #         if pid:
            #             one_tree["process_id"] = pid
            #         # <<< ADD THIS <<<

            #         found = find_process_technology_paths(one_tree, normalized_to_find) or {}
            #         found_list = (found.get("process_technologies") or [])

            #         # resolve guid for this tree and its level from extras_by_guid
            #         level_val = (extras_by_guid.get(tree_guid) or {}).get("level")

            #         # inject level, then dedupe, then sort
            #         if level_val is not None and found_list:
            #             found_list = [_inject_level_before_component_template(it, level_val) for it in found_list]
            #         if found_list:
            #             found_list = _dedupe_techs(found_list)
            #             found_list = _sort_by_seq(found_list)

            #         if found_list:
            #             comp_result[tk] = {
            #                 "templateChainNode_guid": tree_meta.get("templateChainNode_guid"),
            #                 "component_template_id": tree_guid or None,
            #                 "component_id": tree_meta.get("component_id"),
            #                 "extracted_guid": tree_meta.get("extracted_guid"),
            #                 "process_id": tree_meta.get("process_id"),
            #                 "level": level_val if level_val is not None else None,  # tree-level for quick access
            #                 "process_technologies": found_list,
            #             }
            #             found_by_tree[tk] = found_list  # Add only hashable tk as the key


            #     # merge across trees (aligned to AI order), then dedupe + sort
            #     print(f"DEBUG:: [{code}] Merging per-tree results into combined list")
            #     combined_list = _merge_found_across_trees(found_by_tree, normalized_to_find)
            #     combined_list = _dedupe_techs(combined_list)
            #     combined_list = _sort_by_seq(combined_list)

            #     comp_result["process_technologies"] = combined_list
            #     print(f"DEBUG:: [{code}] Combined list length: {len(combined_list)}")

            # else:
            #     # ------ legacy (single-tree) ------
            #     print(f"DEBUG:: [{code}::legacy] Extracting + pruning")
            #     one_tree = extract_single_tree(all_responses, proc_rows, code, tree_key=None)

            #     # derive guid from component_data/component
            #     root_comp = (matches[0].get("component") or matches[0].get("component_data") or {})
            #     legacy_guid = str(root_comp.get("componentTemplate_guid") or "")
            #     if legacy_guid:
            #         one_tree["component_template_id"] = legacy_guid

            #     # NEW: ensure API mapping available for name/type in legacy flow as well
            #     one_tree["_extras_by_guid"] = extras_by_guid or {}

            #     found = find_process_technology_paths(one_tree, normalized_to_find) or {}
            #     found_list = found.get("process_technologies", []) or []

            #     level_val = (extras_by_guid.get(legacy_guid) or {}).get("level")
            # ------ multi-tree: compute per-tree then combine ------
            if tree_keys:
                found_by_tree: Dict[str, List[Dict[str, Any]]] = {}

                for tk in tree_keys:
                    print(f"DEBUG:: [{code}::{tk}] Extracting + pruning")

                    
                    one_tree = extract_single_tree(all_responses, proc_rows, code, tree_key=tk)

                    tree_meta = next((e.get(tk) for e in matches if isinstance(e.get(tk), dict)), {})
                    tree_guid = str(
                        tree_meta.get("component_template_id")
                        or tree_meta.get("extracted_guid")
                        or ((tree_meta.get("componenttemplate") or {}).get("guid"))
                        or ""
                    )
                    if tree_guid:
                        one_tree["component_template_id"] = tree_guid
                    # NEW: inject extras_by_guid...
                    one_tree["_extras_by_guid"] = extras_by_guid or {}
                    
                    #For Correct PAth
                    one_tree["_extras_by_guid"] = extras_by_guid or {}

                    # >>> add this block <<<
                    pid = ""
                    if "tree_meta" in locals() and isinstance(tree_meta, dict):
                        pid = str(
                            tree_meta.get("process_id")
                            or ((((tree_meta.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
                            or ""
                        ).strip()
                    if not pid:
                        pid = str(
                            one_tree.get("process_id")
                            or ((((one_tree.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
                            or ""
                        ).strip()
                    if pid:
                        one_tree["process_id"] = pid
                    # <<< end add >>>

                    

                    
                    
                    found = find_process_technology_paths(one_tree, normalized_to_find) or {}


                    # Ensure tk is a valid hashable type (string, not a dictionary)
                    if isinstance(tk, dict):  # If tk is a dictionary, convert it to a string (or use a suitable identifier)
                        tk = str(tk)  # Convert dict to string or choose another unique identifier

                    # NEW: derive tree-specific guid from original matches entry
                    tree_meta = next((e.get(tk) for e in matches if isinstance(e.get(tk), dict)), {})  # from matches of this component
                    
                    # Ensure tree_meta is not a dictionary before accessing its attributes
                    if not isinstance(tree_meta, dict):
                        raise ValueError(f"Expected a dictionary for tree_meta, but got: {type(tree_meta)}")

                    tree_guid = str(
                        tree_meta.get("component_template_id")
                        or tree_meta.get("extracted_guid")
                        or ((tree_meta.get("componenttemplate") or {}).get("guid"))
                        or ""
                    )
                    
                    if tree_guid:
                        one_tree["component_template_id"] = tree_guid
                    
                     # NEW: inject extras_by_guid for template componentType/name fallback
                    one_tree["_extras_by_guid"] = extras_by_guid or {}
                    # >>> ADD THIS <<<
                    pid = str(
                        tree_meta.get("process_id")
                        or ((((tree_meta.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
                        or ""
                    ).strip()
                    if pid:
                        one_tree["process_id"] = pid
                    # <<< ADD THIS <<<

                    found = find_process_technology_paths(one_tree, normalized_to_find) or {}
                    found_list = (found.get("process_technologies") or [])

                    # resolve guid for this tree and its level from extras_by_guid
                    level_val = (extras_by_guid.get(tree_guid) or {}).get("level")

                    # inject level, then dedupe, then sort
                    if level_val is not None and found_list:
                        found_list = [_inject_level_before_component_template(it, level_val) for it in found_list]
                    if found_list:
                        found_list = _dedupe_techs(found_list)
                        found_list = _sort_by_seq(found_list)

                    if found_list:
                        comp_result[tk] = {
                            "templateChainNode_guid": tree_meta.get("templateChainNode_guid"),
                            "component_template_id": tree_guid or None,
                            "component_id": tree_meta.get("component_id"),
                            "extracted_guid": tree_meta.get("extracted_guid"),
                            "process_id": tree_meta.get("process_id"),
                            "level": level_val if level_val is not None else None,  # tree-level for quick access
                            "process_technologies": found_list,
                        }
                        found_by_tree[tk] = found_list  # Add only hashable tk as the key


                # merge across trees (aligned to AI order), then dedupe + sort
                print(f"DEBUG:: [{code}] Merging per-tree results into combined list")
                # combined_list = _merge_found_across_trees(found_by_tree, normalized_to_find)
                # combined_list = _dedupe_techs(combined_list)
                # combined_list = _sort_by_seq(combined_list)
                if normalized_to_find:
                    combined_list = _merge_found_across_trees(found_by_tree, normalized_to_find)
                else:
                    # if nothing requested, just take everything we found across trees
                    combined_list = []
                    for items in (found_by_tree or {}).values():
                        combined_list.extend(items or [])

                combined_list = _dedupe_techs(combined_list)
                combined_list = _sort_by_seq(combined_list)


                comp_result["process_technologies"] = combined_list
                print(f"DEBUG:: [{code}] Combined list length: {len(combined_list)}")

            else:
                # ------ legacy (single-tree) ------
                print(f"DEBUG:: [{code}::legacy] Extracting + pruning")
                one_tree = extract_single_tree(all_responses, proc_rows, code, tree_key=None)

                # derive guid from component_data/component
                root_comp = (matches[0].get("component") or matches[0].get("component_data") or {})
                legacy_guid = str(root_comp.get("componentTemplate_guid") or "")
                if legacy_guid:
                    one_tree["component_template_id"] = legacy_guid

                # NEW: ensure API mapping available for name/type in legacy flow as well
                one_tree["_extras_by_guid"] = extras_by_guid or {}

                # >>> Ensure process_id is present for correct path (legacy) <<<
                pid = str(
                    one_tree.get("process_id")
                    or ((((one_tree.get("api_response") or {}).get("result") or {}).get("child_stage") or {}).get("guid"))
                    or ""
                ).strip()
                if pid:
                    one_tree["process_id"] = pid
                # <<< end add >>>

                found = find_process_technology_paths(one_tree, normalized_to_find) or {}
                found_list = found.get("process_technologies", []) or []

                level_val = (extras_by_guid.get(legacy_guid) or {}).get("level")


                if level_val is not None and found_list:
                    found_list = [_inject_level_before_component_template(it, level_val) for it in found_list]

                # Deduplicate then final reorder by sequence number
                if found_list:
                    found_list = _dedupe_techs(found_list)
                    found_list = _sort_by_seq(found_list)

                comp_result["process_technologies"] = found_list
                print(f"DEBUG:: Completed legacy processing for component_code: {code}")

            results_by_component[code] = comp_result

        except Exception as ex:
            errors_by_component[code] = str(ex)
            print(f"DEBUG:: Error processing component_code {code}: {str(ex)}")

    return {
        "total_components": len(codes),
        "codes": codes,
        "results": results_by_component,
        "errors": errors_by_component
    }
