import logging
import os
import json
import copy
import requests
import pandas as pd
from typing import Any, Dict, List, Tuple, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
from sqlalchemy import create_engine, text

# --- load .env (optional, only used for DB/LCA base URL if not provided) ---
ORIGIN = os.getenv("ORIGIN") 
REFERER = os.getenv("REFERER")

try:
    from dotenv import load_dotenv
    load_dotenv(override=True)
except Exception:
    pass
# BOM_JSON_PATH = r"F:\BOM\Mtaching\AM\response.json"
# ============================ HELPERS: TOKENS & NORMALIZERS ============================
# Tree.py
from req_context import get_company_id

#use to get Company ID
def use_company_id_anywhere():
    company_id = get_company_id()
    print("company_id =", company_id)
    return company_id


#Strip Bearer Santize the token
def _strip_bearer(value: Optional[str]) -> str:
    """
    Normalize token to RAW (no 'Bearer ' prefix).
    """
    if not value:
        return ""
    v = str(value).strip()
    return v.split(None, 1)[1].strip() if v.lower().startswith("bearer ") else v

####################Client Library Added Function####################

#New Client Library
def fetch_process_by_guid(guids_or_ids: List[str]) -> List[Dict[str, Any]]:
    """
    Accepts GUIDs (string) or numeric IDs (as string) and returns rows:
      [{ guid, id, process_id }]
    """
    refs = [str(x).strip() for x in (guids_or_ids or []) if str(x).strip()]
    if not refs:
        print("No GUIDs/IDs to query.")
        return []

    engine = get_database_connection()
    if engine is None:
        return []

    # Split: GUID strings vs numeric IDs
    guid_list = [r for r in refs if not r.isdigit()]
    id_list: List[int] = []
    for r in refs:
        if r.isdigit():
            try:
                id_list.append(int(r))
            except Exception:
                pass

    rows: List[Dict[str, Any]] = []
    try:
        with engine.connect() as conn:
            if guid_list:
                q_guid = text("""
                    SELECT ct.guid, ct.id, ct."processStageTemplate" AS process_id
                    FROM lca.component_template ct
                    WHERE ct.guid = ANY(:guids)
                """)
                df_g = pd.read_sql(q_guid, conn, params={"guids": guid_list})
                rows.extend(df_g.to_dict(orient="records"))

            if id_list:
                q_id = text("""
                    SELECT ct.guid, ct.id, ct."processStageTemplate" AS process_id
                    FROM lca.component_template ct
                    WHERE ct.id = ANY(:ids)
                """)
                df_i = pd.read_sql(q_id, conn, params={"ids": id_list})
                rows.extend(df_i.to_dict(orient="records"))

        # De-dup by (guid, id)
        seen = set()
        uniq = []
        for r in rows:
            key = (str(r.get("guid") or ""), str(r.get("id") or ""))
            if key not in seen:
                seen.add(key)
                uniq.append(r)
        return uniq
    except Exception as e:
        print("DB query failed:", e)
        return []
    
# Client Library for making tree
def fetch_processStageTemplat_by_guid(guids_or_ids: List[str]) -> List[dict]:
    """
    Input me mixed values ho sakte: UUID guids + numeric IDs (CLIENT_LIBRARY clones).
    Do alag queries chalao aur merge/dedup karo.
    """
    engine = get_database_connection()
    if engine is None: return []

    guid_list = [g for g in guids_or_ids if not str(g).isdigit()]
    id_list   = [int(g) for g in guids_or_ids if str(g).isdigit()]

    rows = []
    with engine.connect() as conn:
        if guid_list:
            q_guid = text("""
                SELECT ct.guid, ct.id, ct."processStageTemplate" AS process_id
                FROM lca.component_template ct
                WHERE ct.guid = ANY(:guids)
            """)
            rows += pd.read_sql(q_guid, conn, params={"guids": guid_list}).to_dict("records")

        if id_list:
            q_id = text("""
                SELECT ct.guid, ct.id, ct."processStageTemplate" AS process_id
                FROM lca.component_template ct
                WHERE ct.id = ANY(:ids)
            """)
            rows += pd.read_sql(q_id, conn, params={"ids": id_list}).to_dict("records")

    # de-dup
    seen, out = set(), []
    for r in rows:
        key = (str(r.get("guid") or ""), str(r.get("id") or ""))
        if key in seen: continue
        seen.add(key); out.append(r)
    return out


# Client Library 
def fetch_component_template_ids_via_parents(component_id: str, company_id: int) -> List[str]:
    logging.debug(f"Fetching component template IDs for component_id={component_id}, company_id={company_id}")
    engine = get_database_connection()
    if engine is None:
        logging.error("No DB engine configured")
        return []

    q = text("""
        WITH RECURSIVE parents AS (
            SELECT DISTINCT c.id, c.public_name, c.component_inputs_ids,
                            c.supply_chain_id, c.component_template_id
            FROM product.component c
            WHERE c.id = :cid AND c.company_id = :company_id

            UNION ALL

            SELECT ch.id, ch.public_name, ch.component_inputs_ids,
                NULL::uuid AS supply_chain_id, ch.component_template_id  -- Corrected to UUID
            FROM product.component ch
            INNER JOIN parents p
                ON p.component_inputs_ids @> array[ch.id::text]
        )
        SELECT DISTINCT id, public_name, component_inputs_ids, supply_chain_id, component_template_id
        FROM parents
        WHERE component_template_id IS NOT NULL;
    """)

    try:
        with engine.connect() as conn:
            df = pd.read_sql(q, conn, params={"cid": str(component_id), "company_id": int(company_id)})
            logging.debug(f"Fetched {len(df)} rows from the database")
        print("DUBUG:: fetch_component_template_ids_via_parents input:", component_id, company_id, "output:", df)
        # breakpoint()
        return df, [str(x) for x in df["component_template_id"].dropna().tolist()]
    except Exception as e:
        logging.error(f"CLIENT_LIBRARY DB lookup failed: {e}")
        return []

# --- helper: central resolver (decides GS API vs Client DB) ---
def resolve_component_template_ids(record: Dict[str, Any], company_id: Optional[int],
                                   guid_to_id_func) -> List[int]:
    """
    Returns list of component_template_id for this record.
    - If CLIENT_LIBRARY -> DB recursive by (selected.id, company_id)
    - Else -> use your existing GS GUID->ID resolver (guid_to_id_func)
    """
    sel = record.get("selected") or {}
    ms = (sel.get("match_status") or {}).get("match_status") or sel.get("match_status")
    is_client = str(ms).upper() == "CLIENT_LIBRARY"

    if is_client:
        comp_id = sel.get("id") or sel.get("component_id")
        try:
            comp_id_int = int(comp_id)
        except Exception:
            print("CLIENT_LIBRARY: invalid selected.id:", comp_id)
            return []
        if company_id is None:
            print("CLIENT_LIBRARY: company_id missing; cannot query DB")
            return []
        return fetch_component_template_ids_via_parents(comp_id_int, int(company_id))

    # GreenStory (normal) path — reuse your existing GUID→ID code
    # record may carry one or many GUIDs; let your existing function return a list[int]
    print("DEBUG:: For Client Library getting ID from Selected")
    return guid_to_id_func(record)



import re

UUID36 = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

def _has_uuid36(val) -> bool:
    s = str(val or '').strip()
    return bool(UUID36.fullmatch(s))

def _norm_guid(s: str) -> tuple[str, str]:
    """Return (raw_lower, flat_nohyphen_lower) for consistent comparisons."""
    raw = (s or '').strip().lower()
    return raw, raw.replace('-', '')

def filter_trees_by_db_match(aggregated: list, db_rows: list) -> list:
    """
    Filter per component ONLY IF any component_id is a 36-char UUID (in component_data or any tree).
    Otherwise, return the component unmodified.

    Matching rules:
      - GUID match: tree.component_template_id (raw/flat) ∈ DB.guid (raw/flat)
      - ID match:   tree.component_template_id (digits only) ∈ DB.id set
      - Pair check: (guid → id) map equals tree.component_id

    If >=1 tree matches -> keep only matched trees (reindexed tree1..treeN).
    If 0 trees match     -> keep component as-is (no pruning).
    """
    if not isinstance(aggregated, list):
        return aggregated

    # ---- Build DB lookups (normalized) ----
    guid_to_id = {}
    guid_set, id_set = set(), set()
    for r in (db_rows or []):
        g = str(r.get("guid") or "").strip()
        i = r.get("id")
        if g:
            g_raw, g_flat = _norm_guid(g)
            guid_set.add(g_raw)
            guid_set.add(g_flat)
            if i is not None:
                guid_to_id[g_raw] = str(i)
                guid_to_id[g_flat] = str(i)
        if i is not None:
            id_set.add(str(i))

    # ---- Gate: run filter only if ANY 36-char component_id exists in this component ----
    def _has_any_uuid36_component_id(entry: dict) -> bool:
        cd = entry.get("component_data", {}) or {}
        if _has_uuid36(cd.get("component_id")):
            return True
        for k, v in entry.items():
            if isinstance(k, str) and k.startswith("tree") and isinstance(v, dict):
                if _has_uuid36(v.get("component_id")):
                    return True
        return False

    filtered = []
    for entry in (aggregated or []):
        if not isinstance(entry, dict):
            filtered.append(entry)
            continue

        comp_data = entry.get("component_data", {}) or {}

        # HARD GATE: skip filtering unless a 36-char component_id is present
        if not _has_any_uuid36_component_id(entry):
            filtered.append(entry)
            continue

        # Collect trees in numeric order
        trees = []
        for k, v in entry.items():
            if isinstance(k, str) and k.startswith("tree") and isinstance(v, dict):
                try:
                    n = int(k[4:])
                except Exception:
                    n = 10**9
                trees.append((n, k, v))
        trees.sort(key=lambda t: t[0])

        matched = []
        comp_id_from_comp = str(comp_data.get("component_id") or "").strip()

        for _, _oldk, tree in trees:
            t_ctid_raw = str(tree.get("component_template_id") or tree.get("extracted_guid") or "").strip()
            t_cid      = str(tree.get("component_id") or comp_id_from_comp or "").strip()

            raw, flat = _norm_guid(t_ctid_raw)
            keep = False

            
            
            # GUID match BUT keep only if (guid -> component_id) pair matches
            if raw and (raw in guid_set or flat in guid_set):
                expected = guid_to_id.get(raw) or guid_to_id.get(flat)
                # expected must be the actual component UUID for this guid
                if not t_cid and expected:
                    tree["component_id"] = expected
                    keep = True
                elif t_cid and expected and t_cid == expected:
                    keep = True
                else:
                    keep = False  # guid mila but pair galat -> reject

            # Numeric-only template id ko accept mat karo (pair verify nahi hota)
            # (intentionally no-op)

            

            if keep:
                matched.append(tree)

        if matched:
            # Keep only matched trees; reindex as tree1..treeN
            new_entry = {"component_data": comp_data}
            for i, v in enumerate(matched, start=1):
                new_entry[f"tree{i}"] = v
            filtered.append(new_entry)
        else:
            # No match -> keep component unchanged
            filtered.append(entry)
    print("DUBUG:: filter_trees_by_db_match input")
    return filtered






#Client Library fetch Company ID

def _get_company_id_for_rec(rec):
    # Priority: record, then environment variable, then request context (request.state.company_id)
    company_id = rec.get("company_id")
    if not company_id:
        company_id = (rec.get("selected") or {}).get("company_id")
    if not company_id:
        company_id = os.getenv("COMPANY_ID")
    
    return company_id
    
#Client Library Injection function
def inject_client_library_component_templates(records):
    out = []
    
    # Loop through the records
    for rec in records or []:
        # Fetch the 'selected' section
        sel = rec.get("selected", {})
        supplier_info = sel.get("supplier_info", {})
        match_status_dict = supplier_info.get("match_status", {})
        
        # Get the actual match_status value
        match_status = match_status_dict.get("match_status") if isinstance(match_status_dict, dict) else match_status_dict
        
        # Debugging log for match_status
        print(f"Processing record with match_status: {match_status}")
        
        # Proceed only if match_status is "CLIENT_LIBRARY"
        if str(match_status).upper() != "CLIENT_LIBRARY":
            print(f"Skipping record due to match_status: {match_status}")
            out.append(rec)
            continue
        
        # Get component ID and company ID
        comp_id = sel.get("id") or sel.get("component_id")
        company_id = _get_company_id_for_rec(rec)
        if not company_id:
            company_id = use_company_id_anywhere()
        
        try:
            comp_id_str = str(comp_id)  # Assuming the ID should be a string
            company_id_int = int(company_id) if company_id else 103  # Default company_id as 103 if missing
            print("DEBUG :: Getiing company_id for Client Library:", company_id_int)
        except ValueError:
            print(f"Invalid component or company IDs: comp_id={comp_id}, company_id={company_id}. Skipping record.")
            out.append(rec)
            continue

        # Fetch component template IDs for the given component and company
        df_data, ct_ids = fetch_component_template_ids_via_parents(comp_id_str, company_id_int)
        # breakpoint()
        # Debugging log for fetched ct_ids
        print(f"Fetched ct_ids: {ct_ids}")
        # ct_ids = list(dict.fromkeys(map(str, ct_ids)))
        # make order-stable & unique
        ct_ids = list(dict.fromkeys(map(str, ct_ids)))
        # make order-stable & unique
        ct_ids = list(dict.fromkeys(map(str, ct_ids)))




        # If no ct_ids are found, skip processing for this record
        if not ct_ids:
            print(f"No template ids found for component_id={comp_id_str}. Skipping record.")
            out.append(rec)
            continue

        # Create clones for each template ID
        for idx, ct_id in enumerate(ct_ids, 1):
            clone = copy.deepcopy(rec)  # Create a deep copy to avoid modifying the original record

            # Modify the clone's selected section
            csel = clone.setdefault("selected", {})
            csel["component_template_id"] = str(ct_id)

            # Find the matching id from df_data where component_template_id matches ct_id
            matching_row = df_data[df_data['component_template_id'] == str(ct_id)]
            # breakpoint()

            if matching_row.empty:
                print(f"No match found for component_template_id: {ct_id}. Skipping this template.")
                continue  # Skip this template ID if no match is found

            
            
            
            ids_series = matching_row['id'].astype(str)
            candidates = set(ids_series.tolist())

            selected_id = str((sel.get("id") or sel.get("component_id") or "")).strip()

            # strict: sirf sahi wali pair
            if selected_id and selected_id in candidates:
                matched_id = selected_id
            elif len(candidates) == 1:
                matched_id = ids_series.iloc[0]
            else:
                print(f"Ambiguous mapping for template {ct_id}: {list(candidates)} — skipping this template.")
                continue  # sirf sahi wali chahiye → ambiguous skip

            csel["component_id"] = str(matched_id)
            print("DEBUG :: Matched component_id for template_id {ct_id}: {matched_id}")
            c_clo = clone.setdefault("component", {})
            c_clo["component_template_id"] = str(ct_id)
            c_clo["component_id"] = str(matched_id)
            c_clo["extracted_guid"] = str(ct_id)


            
            
            
            
            
            
            
            
            
            
            
            # Add metadata for the variant and template ID
            meta = clone.setdefault("meta", {})
            meta["client_library_variant"] = idx
            meta["client_library_template_id"] = ct_id

            # Debugging log for the modified clone
            print(f"Appending clone with template_id: {ct_id} and matched component_id: {matched_id}")

            # Append the modified clone to the output list
            out.append(clone)

    print(f"Output contains {len(out)} records.")
    return out


#Final to Drop Tree IF ID Mismatched with DB
def drop_mismatch_trees(aggregated, component_id, company_id):
    # DB se allowed map lao: {template_guid_or_id -> set(component_uuid)}
    df_allowed, _ = fetch_component_template_ids_via_parents(str(component_id), int(company_id))
    allowed = {}
    for _, r in df_allowed.iterrows():
        allowed.setdefault(str(r['component_template_id']), set()).add(str(r['id']))

    out = []
    for entry in aggregated:
        if not isinstance(entry, dict):
            out.append(entry); continue

        base = {"component_data": entry.get("component_data", {})}
        kept = []
        # tree1, tree2, ...
        keys = sorted([k for k in entry if str(k).startswith("tree")],
                      key=lambda k: int(k[4:]))
        for k in keys:
            t = entry[k]
            ct = str(t.get("component_template_id"))
            cid = str(t.get("component_id"))
            if cid and cid in allowed.get(ct, set()):
                kept.append(t)

        if kept:
            for i, t in enumerate(kept, 1):
                base[f"tree{i}"] = t
            out.append(base)
        else:
            # nothing matched → keep original or empty, your call
            out.append(base)
    return out




















####################GreenStory Library Added Function####################


def _nps_headers_from_auth(nps_auth: Optional[Dict[str, str]]) -> Dict[str, str]:
    """
    Build NPS headers purely from provided nps_auth dict:
      {
        "access_token": "...",  # may include 'Bearer ' or raw
        "id_token": "...",      # gs-id-token
        "refresh_token": "...", # gs-refresh-token
        "origin": "https://app-dev.greenstory.ca",
        "referer": "https://app-dev.greenstory.ca/",
        "ua": "GS-Integrator/1.0"
      }
    """
    h = {
        "accept": "application/json, text/plain, */*",
        "origin": (nps_auth or {}).get("origin") or ORIGIN,
        "referer": (nps_auth or {}).get("referer") or REFERER,
        "user-agent": (nps_auth or {}).get("ua") or "GS-Integrator/1.0",
    }
    at = (nps_auth or {}).get("authorization") or (nps_auth or {}).get("access_token")
    if at:
        h["authorization"] = at if str(at).lower().startswith("bearer ") else f"Bearer {at}"
    idt = (nps_auth or {}).get("gs-id-token") or (nps_auth or {}).get("id_token")
    if idt:
        h["gs-id-token"] = idt.strip()
    rt = (nps_auth or {}).get("gs-refresh-token") or (nps_auth or {}).get("refresh_token")
    if rt:
        h["gs-refresh-token"] = rt.strip()
    print("DUBUG:: NPS HEADERS:")
    return h

def _ensure_list_guids(x) -> List[str]:
    """
    Convert input into a list of strings, split on comma/semicolon/space if needed,
    drop empties, and de-duplicate preserving order.
    """
    if x is None:
        return []
    if isinstance(x, list):
        vals = x
    elif isinstance(x, str):
        # split on commas/semicolons/whitespace
        s = x.replace(";", ",").replace("|", ",")
        parts = []
        for chunk in s.split(","):
            parts.extend(chunk.strip().split())
        vals = [p.strip() for p in parts if p.strip()]
        if not vals:
            vals = [x.strip()]
    else:
        vals = [str(x)]

    seen, out = set(), []
    for v in vals:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    print("DUBUG:: _ensure_list_guids input:", x, "output:", out)

    return out

def _ensure_dict(api_response: Any) -> Dict[str, Any]:
    if isinstance(api_response, dict):
        return api_response
    if isinstance(api_response, str):
        try:
            return json.loads(api_response)
        except Exception:
            return {}
    return {}

# ============================ EXTRACTION FROM BOM ============================

#Get componentTemplate_guid from Components -> Selected BOM JSON
def extract_components_with_guid(src: Any) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """
    Accepts:
      - a file path (str / os.PathLike) to a JSON file, OR
      - an in-memory dict with the expected structure.
    Returns:
      pretty_json_str, final_data(list of normalized component records), ids_guids(list[str]) [unused]
    """
    # load data
    if isinstance(src, (str, os.PathLike)):
        path = str(src)
        if not os.path.exists(path):
            return "Error: File not found.", [], []
        with open(path, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except Exception as e:
                return f"Error: Invalid JSON. {e}", [], []
    elif isinstance(src, dict):
        data = src
    else:
        return "Error: Unsupported input type. Expected file path or dict.", [], []

    # components list detection
    components = None
    if isinstance(data, dict):
        candidates = [
            (data.get("extracted_data") or {}).get("components"),
            data.get("components"),
            (data.get("data") or {}).get("components"),
        ]
        for cand in candidates:
            if isinstance(cand, list):
                components = cand
                break
    if not isinstance(components, list):
        return "Error: Invalid components structure.", [], []

    # category info (optional)
    category_info = {}
    try:
        pd0 = (data.get("product_details") or [{}])[0]
        pd0_sel = pd0.get("selected") or pd0.get("matched_with") or pd0.get("extracted") or {}
        category_info = {
            "category_name": pd0_sel.get("category_name"),
            "sub_category_name": pd0_sel.get("sub_category_name"),
        }
    except Exception:
        category_info = {}

    # normalize
    final_data: List[Dict[str, Any]] = []
    for idx, item in enumerate(components):
        extracted = item.get("extracted") or {}
        selected = item.get("selected") or item.get("matched_with") or {}

        component = {
            "component_index": idx,
            "component_code": extracted.get("component_code"),
            "component_name": extracted.get("component_name"),
            "component_type": extracted.get("component_type"),
            "component_composition": extracted.get("component_composition"),
            "component_supplier": extracted.get("component_supplier"),
            "component_weight": extracted.get("component_weight"),
            "component_weight_unit": extracted.get("component_weight_unit"),
            "is_primary": extracted.get("is_primary"),

            # selected component template
            "componentTemplate_guid": selected.get("componentTemplate_guid") or selected.get("component_template_guid"),
            "componentTemplate_id": selected.get("componentTemplate_id") or selected.get("component_template_id"),

            # chain node GUID flat keys
            "templateChainNode_guid": (
                selected.get("templateChainNode_guid")
                or selected.get("template_chain_node_guid")
                or selected.get("templateChainNodeGuid")
                or selected.get("id")
            ),
        }
        # nested chain node object
        if isinstance(selected.get("templateChainNode"), dict):
            component["templateChainNode_obj"] = selected.get("templateChainNode")

        rec = {
            "category_info": category_info,
            "component": component,
            "selected": selected,
            "extracted": extracted,
        }
        final_data.append(rec)

    # pretty_str = json.dumps(final_data, indent=2, ensure_ascii=False)
    # pretty_str = json.dumps(final_data, indent=2, ensure_ascii=False, default=str)
    pretty_str = json.dumps(serialize_dates(final_data), indent=2, ensure_ascii=False)


    return pretty_str, final_data, []

# ========================= NPS TEMPLATE-CHAIN LOOKUP =========================
import datetime

def serialize_dates(obj):
    if isinstance(obj, dict):
        return {k: serialize_dates(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [serialize_dates(i) for i in obj]
    elif isinstance(obj, datetime.datetime):
        return obj.isoformat()
    return obj
#Call API to Get Component Template IDs by Chain Node GUID
def _extract_chain_guids_from_record(rec: Dict[str, Any]) -> List[str]:
    """
    Extract one or many chain-node GUIDs from:
      - component.templateChainNode_guid / variations
      - selected.templateChainNode_guid / variations
      - nested selected.templateChainNode.guid or component.templateChainNode.guid
    """
    comp = rec.get("component", {}) or {}
    sel = rec.get("selected") or {}

    # flat keys
    chain = (
        comp.get("templateChainNode_guid")
        or comp.get("template_chain_node_guid")
        or comp.get("templateChainNodeGuid")
        or sel.get("templateChainNode_guid")
        or sel.get("template_chain_node_guid")
        or sel.get("templateChainNodeGuid")
        or sel.get("id")
    )
    guids = _ensure_list_guids(chain)

    # nested objects
    for container in (comp, sel):
        tcn = container.get("templateChainNode")
        if isinstance(tcn, dict):
            ng = tcn.get("guid") or tcn.get("nodeGuid") or tcn.get("id")
            guids.extend(_ensure_list_guids(ng))

    # de-dup order-preserving
    seen, out = set(), []
    for v in guids:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    print("DUBUG:: _extract_chain_guids_from_record input:","output:", out)
    return out


def fetch_component_template_ids_by_chain_node(
    template_chain_node_guid: str,
    nps_auth: Optional[Dict[str, str]] = None,
    base_url: Optional[str] = None,
    timeout: int = 15,
) -> Tuple[List[str], Dict[str, Any]]:
    if not template_chain_node_guid:
        return [], {"ok": False, "error": "empty template_chain_node_guid"}

    base = (base_url or "https://new-product-service-dev.greenstory.ca").rstrip("/")
    headers = _nps_headers_from_auth(nps_auth)

    def _call(params):
        url = f"{base}/api/2023-03/component/component-template-chain"
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=timeout)
            try:
                payload = resp.json()
            except ValueError:
                payload = {"_raw": resp.text}
            return resp, payload
        except Exception as e:
            return None, {"ok": False, "error": str(e)}

    tried = []
    ids: List[str] = []
    extras_by_guid: Dict[str, Dict[str, Any]] = {}

    for key in ("templateChainNodeGuid", "templateChainNode_guid", "templateChainNodeguid"):
        params = {key: template_chain_node_guid}
        resp, payload = _call(params)
        tried.append({"status": getattr(resp, "status_code", None), "params": params})
        if not (resp and resp.ok):
            continue

        data = (payload or {}).get("data") or (payload or {}).get("result", {}).get("data") or []
        for row in data:
            gid = None
            ct_guid = (
                row.get("component_template_id")
                or row.get("component_template_guid")
                or row.get("componentTemplateGuid")
                or row.get("componentTemplate_guid")
                or row.get("componentTemplateGUID")
            )
            if ct_guid:
                gid = str(ct_guid)
            else:
                comp_tpl = row.get("componenttemplate")
                if isinstance(comp_tpl, dict):
                    g = comp_tpl.get("guid")
                    if g:
                        gid = str(g)

            if gid:
                ids.append(gid)
                if gid not in extras_by_guid:
                    extras_by_guid[gid] = {
                        "level": row.get("level"),
                        "componenttemplate": row.get("componenttemplate"),
                    }
        # breakpoint()
        if ids:
            break

    # de-dup preserving order
    seen, uniq = set(), []
    for v in ids:
        if v and v not in seen:
            seen.add(v)
            uniq.append(v)

    filtered_extras = {g: extras_by_guid[g] for g in uniq if g in extras_by_guid}
    return (uniq, {"ok": bool(uniq), "tried": tried, "extras_by_guid": filtered_extras})


def expand_components_with_chain_node_ids(
    final_data: List[Dict[str, Any]],
    nps_auth: Optional[Dict[str, str]] = None,
    nps_base_url: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    expanded: List[Dict[str, Any]] = []
    c_found, c_missing, c_ids = 0, 0, 0
    # Guard: empty input still returns tuple
    if not isinstance(final_data, list) or not final_data:
        return [], {"chain_node_found": 0, "chain_node_missing": 0, "nps_ids_total": 0}

    for rec in final_data:
        comp = rec.get("component") or {}
        sel = rec.get("selected") or {}
        base = copy.deepcopy(rec)

        chain_guids = _extract_chain_guids_from_record(rec)
        # --- Client Library: respect injected component_template_id; bypass chain GUIDs ---
        if (rec.get("meta") or {}).get("client_library_variant"):
            ctid = ( (rec.get("component") or {}).get("component_template_id")
                    or (rec.get("selected") or {}).get("component_template_id") )
            if ctid:
                base = copy.deepcopy(rec)
                if isinstance(base.get("component"), dict):
                    base["component"]["extracted_guid"] = str(ctid)
                    base["component"]["component_template_id"] = str(ctid)
                else:
                    base["extracted_guid"] = str(ctid)
                    base["component_template_id"] = str(ctid)
                expanded.append(base)
                continue  # ← yahan chain GUID wali logic skip ho jayegi


        # collect fallbacks
        fallback_vals: List[str] = []
        for k in ("componentTemplate_guid", "component_template_guid", "componentTemplate_id", "component_template_id"):
            v = comp.get(k) or sel.get(k)
            if v:
                fallback_vals.extend(_ensure_list_guids(v))
        fallback_vals = [x for x in fallback_vals if not str(x).isdigit()]
        seen_f, f_uniq = set(), []
        for v in fallback_vals:
            if v and v not in seen_f:
                seen_f.add(v)
                f_uniq.append(v)

        if not chain_guids:
            c_missing += 1
            if f_uniq:
                c_ids += len(f_uniq)
                for i, cid in enumerate(f_uniq):
                    clone = copy.deepcopy(base) if i > 0 else base
                    if isinstance(clone.get("component"), dict):
                        clone["component"]["extracted_guid"] = str(cid)
                        clone["component"]["component_template_id"] = str(cid)
                    else:
                        clone["extracted_guid"] = str(cid)
                        clone["component_template_id"] = str(cid)
                    expanded.append(clone)
            else:
                expanded.append(base)
            continue

        # Chain GUIDs present → fetch IDs
        c_found += 1
        all_ids: List[str] = []
        tries = []
        # Optional aggregation if you implemented extras_by_guid earlier
        extras_agg: Dict[str, Dict[str, Any]] = {}

        for chg in chain_guids:
            ids, info = fetch_component_template_ids_by_chain_node(
                chg, nps_auth=nps_auth, base_url=nps_base_url
            )
            tries.append(info)
            for v in ids or []:
                if v and v not in all_ids:
                    all_ids.append(v)
            # If you added extras_by_guid in fetcher, merge it here safely
            if isinstance(info, dict):
                for g, ex in (info.get("extras_by_guid") or {}).items():
                    if g not in extras_agg:
                        extras_agg[g] = ex

        # Attach debug
        if isinstance(base.get("component"), dict):
            base["component"]["template_chain"] = {
                "tries": tries,
                # present only if populated
                **({"extras_by_guid": extras_agg} if extras_agg else {})
            }
        else:
            base["template_chain"] = {
                "tries": tries,
                **({"extras_by_guid": extras_agg} if extras_agg else {})
            }

        # Fallback if needed
        final_ids = all_ids if all_ids else f_uniq
        if not final_ids:
            expanded.append(base)
            continue

        c_ids += len(final_ids)

        # clone records for all final_ids
        first = copy.deepcopy(base)
        if isinstance(first.get("component"), dict):
            first["component"]["extracted_guid"] = str(final_ids[0])
            first["component"]["component_template_id"] = str(final_ids[0])
        else:
            first["extracted_guid"] = str(final_ids[0])
            first["component_template_id"] = str(final_ids[0])
        expanded.append(first)

        for cid in final_ids[1:]:
            clone = copy.deepcopy(base)
            if isinstance(clone.get("component"), dict):
                clone["component"]["extracted_guid"] = str(cid)
                clone["component"]["component_template_id"] = str(cid)
            else:
                clone["extracted_guid"] = str(cid)
                clone["component_template_id"] = str(cid)
            expanded.append(clone)

    # Final guaranteed return
    return expanded, {
        "chain_node_found": c_found,
        "chain_node_missing": c_missing,
        "nps_ids_total": c_ids,
    }

# =================== DB CONNECTION + GUID → PROCESS_ID ===================

def get_database_connection():
    db_host = os.getenv("DB_HOST")
    db_name = os.getenv("DB_NAME")
    db_user = os.getenv("DB_USER")
    db_password = os.getenv("DB_PASSWORD")
    db_schema = os.getenv("DB_SCHEMA", "lca")

    if not all([db_host, db_name, db_user, db_password]):
        print("Database configuration missing in environment.")
        return None

    url = f"postgresql+psycopg2://{db_user}:{db_password}@{db_host}/{db_name}"
    try:
        engine = create_engine(url, connect_args={"options": f"-c search_path={db_schema}"})
        return engine
    except Exception as e:
        print("Error creating DB engine:", e)
        return None
    



def generate_process_requests(
    guid_to_process_rows: List[Dict[str, Any]],
    components: List[Dict[str, Any]],
    lca_base_url: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Build GET requests to /api/v1/process-stage-template/{process_id} for each component_template_id.
    Now allows multiple trees per component (no dedup on component_index).
    """
    base = (lca_base_url or os.getenv("LCA_DOMAIN", "")).rstrip("/")
    if not base:
        print("LCA base URL missing; set lca_base_url or LCA_DOMAIN")
    base_url = f"{base}/api/v1/process-stage-template"
    print("DUBUG:: LCA BASE URL:", base_url)

    # Build maps by guid and id
    guid_map: Dict[str, Any] = {}
    id_map: Dict[str, Any] = {}
    for row in guid_to_process_rows:
        g = str(row.get("guid") or "").strip()
        rid = row.get("id")
        pid = row.get("process_id")
        if g:
            guid_map[g] = pid
        if rid is not None:
            id_map[str(rid)] = pid

    reqs: List[Dict[str, Any]] = []

    # build requests for each component_template_id separately
    for item in components:
        comp = item.get("component") or {}
        extracted_ref = comp.get("extracted_guid") or item.get("extracted_guid")
        if not extracted_ref:
            continue

        ref_str = str(extracted_ref)
        process_id = guid_map.get(ref_str) or id_map.get(ref_str)
        if not process_id:
            continue

        comp_idx = comp.get("component_index")
        ctid = str(comp.get("component_template_id") or ref_str)

        # no deduplication now → allow multiple trees
        reqs.append({
            "component_index": comp_idx,
            "process_id": process_id,
            "component_template_id": ctid,
            "component": comp,
            "component_str": json.dumps(comp, ensure_ascii=False),
            "url": f"{base_url}/{process_id}",
        })

    return reqs

def fetch_url(item: Dict[str, Any], raw_token: str) -> Dict[str, Any]:
    token = _strip_bearer(raw_token)  # normalize to raw
    headers = {
        "accept": "application/json",
        "authorization": f"Bearer {token}" if token else ""
    }
    url = item["url"]
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        try:
            payload = resp.json()
        except ValueError:
            payload = resp.text
        # print("DUBUG:: fetch_url input:", item, "status:", resp.status_code, "output:", payload)    
        return {
            "component_index": item.get("component_index"),
            "process_id": item["process_id"],
            "component": item["component"],
            ""
            "api_response": payload,
            "status_code": resp.status_code,
            "url": url
        }
    except Exception as e:
        return {
            "component_index": item.get("component_index"),
            "process_id": item["process_id"],
            "component": item["component"],
            "api_response": {"error": str(e)},
            "status_code": None,
            "url": url
        }

def fetch_multiple_response(items: List[Dict[str, Any]], raw_token: str, max_workers: int = 6) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    if not items:
        return results
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        future_map = {ex.submit(fetch_url, it, raw_token): it for it in items}
        for fut in as_completed(future_map):
            results.append(fut.result())
    return results

# ====================== PROCESS TREE → TECHNOLOGIES ======================

def _collect_process_technology_names(api_response: Any) -> List[str]:
    data = _ensure_dict(api_response)
    root = data.get("result") or data.get("data") or data
    if not isinstance(root, dict):
        return []
    seen = set()
    ordered: List[str] = []

    stack = [root]
    while stack:
        node = stack.pop()
        # direct child_technology on this node
        tech = (node.get("child_technology") or {}).get("name")
        if tech and tech not in seen:
            seen.add(tech)
            ordered.append(tech)
        # children arrays (two typical shapes)
        for ch in node.get("children") or []:
            stack.append(ch)
        cs = node.get("child_stage") or {}
        if isinstance(cs, dict):
            for cc in cs.get("children") or []:
                stack.append(cc)
    return ordered

def add_process_technologies(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for r in records:
        comp = r.get("component") or {}
        techs = _collect_process_technology_names(r.get("api_response"))

        new_comp = {}
        for k, v in comp.items():
            new_comp[k] = v
            if k == "extracted_guid":
                new_comp["process_technologies"] = techs
        if "extracted_guid" not in comp:
            new_comp["process_technologies"] = techs

        nr = copy.deepcopy(r)
        nr["component"] = new_comp
        nr["component_index"] = r.get("component_index", new_comp.get("component_index"))
        out.append(nr)
    return out



#     return [v for _, v in sorted(groups.items(), key=lambda kv: kv[0])]
def aggregate_from_expanded_and_api(
    expanded: List[Dict[str, Any]],
    enriched_records: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    # 1) Build api_index = {(component_index, extracted_guid): enriched_record}
    api_index: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for r in (enriched_records or []):
        comp_r = r.get("component") or {}
        key = (r.get("component_index", comp_r.get("component_index", -1)),
               comp_r.get("extracted_guid"))
        api_index[key] = r
    # breakpoint()
    # 2) Group per component_index and emit tree1/tree2/...
    groups: Dict[int, Dict[str, Any]] = {}
    for rec in expanded:
        comp = rec.get("component") or {}
        idx = comp.get("component_index", -1)
        guid = comp.get("extracted_guid") or rec.get("extracted_guid")

        if idx not in groups:
            base_comp = copy.deepcopy(comp)
            base_comp.pop("extracted_guid", None)
            base_comp.pop("process_technologies", None)
            groups[idx] = {"component_data": base_comp}

        tnum = 1 + sum(1 for k in groups[idx] if str(k).startswith("tree"))
        r = api_index.get((idx, guid))

        # Optional extras pulled from expansion step if available
        extras_by_guid = ((comp.get("template_chain") or {}).get("extras_by_guid")) or {}
        extras = extras_by_guid.get(guid, {}) or {}
        groups[idx][f"tree{tnum}"] = {
            "component_template_id": comp.get("component_template_id") or guid,
            "extracted_guid": guid,
            "component_id": comp.get("component_id"),
            "process_id": (r or {}).get("process_id"),
            "process_technologies": (((r or {}).get("component", {}) or {}).get("process_technologies", [])),
            "api_response": (r or {}).get("api_response"),
            "request_url": (r or {}).get("url"),
            "status_code": (r or {}).get("status_code"),
            # NEW fields:
            "level": extras.get("level"),
            "componenttemplate": extras.get("componenttemplate"),
        }

    return [v for _, v in sorted(groups.items(), key=lambda kv: kv[0])]



def aggregate_trees_per_component(enriched_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[int, Dict[str, Any]] = {}
    for r in enriched_records:
        idx = r.get("component_index")
        comp = r.get("component") or {}
        if idx is None:
            idx = comp.get("component_index", -1)

        if idx not in groups:
            base_comp = copy.deepcopy(comp)
            base_comp.pop("extracted_guid", None)
            base_comp.pop("process_technologies", None)
            groups[idx] = {"component_data": base_comp}

        tnum = 1 + sum(1 for k in groups[idx].keys() if str(k).startswith("tree"))

        guid = comp.get("extracted_guid")
        extras_by_guid = ((comp.get("template_chain") or {}).get("extras_by_guid")) or {}
        extras = extras_by_guid.get(guid, {}) or {}

        groups[idx][f"tree{tnum}"] = {
            "component_template_id": comp.get("component_template_id") or comp.get("extracted_guid"),
            "extracted_guid": comp.get("extracted_guid"),
            "process_id": r.get("process_id"),
            "process_technologies": (comp.get("process_technologies") or []),
            "api_response": r.get("api_response"),
            "request_url": r.get("url"),
            "status_code": r.get("status_code"),
            # NEW:
            "level": extras.get("level"),
            "componenttemplate": extras.get("componenttemplate"),
        }

    out = [v for _, v in sorted(groups.items(), key=lambda kv: kv[0])]
    return out


def aggregate_minimal_trees(components_with_guids: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[int, Dict[str, Any]] = {}
    for rec in components_with_guids:
        comp = rec.get("component") or {}
        idx = comp.get("component_index", -1)
        guid = comp.get("extracted_guid") or rec.get("extracted_guid")

        if idx not in groups:
            base_comp = copy.deepcopy(comp)
            base_comp.pop("extracted_guid", None)
            groups[idx] = {"component_data": base_comp}

        if guid:
            tnum = 1 + sum(1 for k in groups[idx].keys() if str(k).startswith("tree"))

            extras_by_guid = ((comp.get("template_chain") or {}).get("extras_by_guid")) or {}
            extras = extras_by_guid.get(guid, {}) or {}

            groups[idx][f"tree{tnum}"] = {
                "component_template_id": comp.get("component_template_id") or guid,
                "extracted_guid": guid,
                "process_id": None,
                "process_technologies": [],
                "api_response": None,
                "request_url": None,
                "status_code": None,
                # NEW:
                "level": extras.get("level"),
                "componenttemplate": extras.get("componenttemplate"),
            }

    out = [v for _, v in sorted(groups.items(), key=lambda kv: kv[0])]
    return out




# ============================ ORCHESTRATOR ============================

def process_bom_json(
    data_or_path: Any,
    lca_access_token_raw: str,
    nps_auth: Optional[Dict[str, str]] = None,
    lca_base_url: Optional[str] = None,
    nps_base_url: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    1) extract components from dict or JSON file
    2) expand with templateChainNode GUID -> component_template GUID(s)
    3) map extracted_guid -> process_id via DB
    4) build process requests + parallel fetch
    5) attach process_technologies
    6) group per component (component_data + tree1/tree2/...)
    """
    pretty, final_data, _ = extract_components_with_guid(data_or_path)
    # inject_client_library_component_templates(final_data)
    # ADD THIS (reassign!):
    final_data = inject_client_library_component_templates(final_data)

    print("DEBUG : Extracted components")

    # expand (supports multiple chain-node GUIDs)
    expanded, counters = expand_components_with_chain_node_ids(
        final_data, nps_auth=nps_auth, nps_base_url=nps_base_url
    )
    print(
        f"NPS expand → chain_node_found: {counters['chain_node_found']}, "
        f"chain_node_missing: {counters['chain_node_missing']}, "
        f"component_template_ids_found: {counters['nps_ids_total']}"
    )
    # 🔁 Fallback: if no expansion from NPS, use DB-selected IDs directly
    if not expanded:
        print("DEBUG:: No NPS expansion; falling back to selected.id from components.")
        expanded = []
        for rec in final_data:
            comp = rec.get("component") or {}
            sel = rec.get("selected") or {}
            cid = sel.get("id") or sel.get("component_template_id") or comp.get("component_template_id")
            if cid:
                clone = copy.deepcopy(rec)
                if "component" in clone:
                    clone["component"]["extracted_guid"] = str(cid)
                    clone["component"]["component_template_id"] = str(cid)
                else:
                    clone["extracted_guid"] = str(cid)
                    clone["component_template_id"] = str(cid)
                expanded.append(clone)
        print(f"DEBUG:: Added {len(expanded)} components from DB-selected IDs.")

    # collect GUIDs after NPS
    ids_guids: List[str] = []
    for rec in expanded:
        g = (rec.get("component") or {}).get("extracted_guid") or rec.get("extracted_guid")
        if g:
            ids_guids.append(str(g))
    print("GUIDs after NPS expansion:", len(ids_guids))

    # DB map
    guid_to_process_rows = fetch_process_by_guid(ids_guids)
    print("DB rows (guid -> process_id):", len(guid_to_process_rows))

    # Build LCA requests and fetch
    reqs = generate_process_requests(guid_to_process_rows, expanded, lca_base_url=lca_base_url)
    print("Process requests:", len(reqs))
    api_records = fetch_multiple_response(reqs, lca_access_token_raw)
    print("Process API responses:", len(api_records))


    if api_records:
        enriched = add_process_technologies(api_records)
        aggregated = aggregate_from_expanded_and_api(expanded, enriched)
        aggregated = filter_trees_by_db_match(aggregated, guid_to_process_rows)

        # aggregated = filter_trees_by_db_match(aggregated, guid_to_process_rows)
    else:
        aggregated = aggregate_minimal_trees(expanded)
    aggregated = filter_trees_by_db_match(aggregated, guid_to_process_rows)

    return aggregated



# tree.py =================================== MAIN (optional) ===================================

if __name__ == "__main__":

    json_input = os.getenv("BOM_JSON_PATH", "").strip()
    lca_token_env = os.getenv("LCA_ACCESS_TOKEN", "").strip()


    nps_auth_env = {
        "access_token": "Bearer eyJraWQiOiJrYldmemY5dHlYRUJqV2hkdHQxb2hHWk5KbnhoOWFJRVlZMnhQRTV0cTNVPSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIzODhlMzIxNy05NTBkLTRmZWMtYWUwNi1jMDZhYjg2NzQyNDkiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFwcC1hZG1pbiIsImludGVybmFsXC9ncy1hZG1pbiIsImN1c3RvbWVyLXBvcnRhbFwvYWRtaW4iLCJsY2FcL2FuYWx5c3QiLCJncy1hcHAtYWRtaW5cL2dzLWFkbWluIiwiaW50ZXJuYWxcL2xjYSJdLCJpc3MiOiJodHRwczpcL1wvY29nbml0by1pZHAuYXAtc291dGgtMS5hbWF6b25hd3MuY29tXC9hcC1zb3V0aC0xX1p6OEFOTmwzcCIsImNsaWVudF9pZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiJiMDRiOWFlMS1mZjQyLTQyNGEtOTIwNC1jM2NkNjYyZTRhYTMiLCJ0b2tlbl91c2UiOiJhY2Nlc3MiLCJzY29wZSI6ImF3cy5jb2duaXRvLnNpZ25pbi51c2VyLmFkbWluIiwiYXV0aF90aW1lIjoxNzYxNjMxMDc0LCJleHAiOjE3NjE3MTc0NzQsImlhdCI6MTc2MTYzMTA3NCwianRpIjoiZmQyNzQ2MWYtNmI4YS00ZmQ3LWJhYjUtYTAyNDFhMWEyMzE0IiwidXNlcm5hbWUiOiJhbmlydWRoQGdyZWVuc3RvcnkuaW8ifQ.fDG2wKWblJbWIeqh_VXToNc-tvHYJooZ1HyH4LzssZ1pKLGvas1yHqTNpcgvXD6j25QpDlHD4vMOYk6bK328E6Rf7jnnc620m6tf9wt3RNG2YmNFYcSkBz15OQxi9iq3G42RVkniDJ0D2gyMC2zRGUiQmVOkgAfNdzHPLi2qfWtNa1AfMp1lGfZunDN19RtRRKIZ3R1VmNdgiuF3n-EYAetH-o0ke12Y6tu-ynVZd_ur5Cwqf-cn04z3yl_OjXQ198OIuf7F6KZfJYofMs2oBQj5wuFp7BlzwWe-ELPDycqbWkgL0WE2wfCA_hDZnrZZdWsKg0CGHvelyeOiUTuzkg",
        "id_token": "eyJraWQiOiJaQVF3OFQ3cllKNjFoam5lVzZtVGFiaDZoQmJrc1psOGtoUmhnaXN4dTl3PSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIzODhlMzIxNy05NTBkLTRmZWMtYWUwNi1jMDZhYjg2NzQyNDkiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFwcC1hZG1pbiIsImludGVybmFsXC9ncy1hZG1pbiIsImN1c3RvbWVyLXBvcnRhbFwvYWRtaW4iLCJsY2FcL2FuYWx5c3QiLCJncy1hcHAtYWRtaW5cL2dzLWFkbWluIiwiaW50ZXJuYWxcL2xjYSJdLCJlbWFpbF92ZXJpZmllZCI6dHJ1ZSwiaXNzIjoiaHR0cHM6XC9cL2NvZ25pdG8taWRwLmFwLXNvdXRoLTEuYW1hem9uYXdzLmNvbVwvYXAtc291dGgtMV9aejhBTk5sM3AiLCJjb2duaXRvOnVzZXJuYW1lIjoiYW5pcnVkaEBncmVlbnN0b3J5LmlvIiwiY3VzdG9tOmNvbXBhbnlfaWQiOiIxMDMiLCJjdXN0b206Y29tcGFueSI6IkRlbW8gY29tcGFueSIsImF1ZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiJiMDRiOWFlMS1mZjQyLTQyNGEtOTIwNC1jM2NkNjYyZTRhYTMiLCJ0b2tlbl91c2UiOiJpZCIsImF1dGhfdGltZSI6MTc2MTYzMTA3NCwiZXhwIjoxNzYxNzE3NDc0LCJpYXQiOjE3NjE2MzEwNzQsImVtYWlsIjoiYW5pcnVkaEBncmVlbnN0b3J5LmlvIn0.JFKWNp00IqvSy0jBbKUCZeCqaqgJHpQKr_H0Iuxl1oN8j7juv9uqAQEM8qk4ZcOZ-sN0pUcNlsMSocy2Y5n2rYVFI1xfZYb9qnjful7NpPEna5R4AO_XmF0OVWnHkIKK0R_nxNEa0e7Yk1JWydQSBZcf13SZTVJHQ29GgHuOgCwf70h3YzHXZ3sVKG0dAB2zr0uxKhCBsXUkZzhy2XWv3hCr26zrfUTQ7ywmK89uZDmffbsaESGvqYgOj6odjSSfv4ovxAQlHkNxfvK2UJmg8V9qUahfKQL_bCAJn7eb8NFAlNx-vP-rwhc4SlDQej2cRwvGVc8tyATImEgVYPG3EA",
        "origin": os.getenv("NPS_ORIGIN", "https://app-dev.greenstory.ca"),
        "referer": os.getenv("NPS_REFERER", "https://app-dev.greenstory.ca/"),
        "ua": os.getenv("NPS_UA", "GS-Integrator/1.0"),
    }

    if not json_input or not os.path.exists(json_input):
        print("Set BOM_JSON_PATH env to your input JSON path.")
        print("Current BOM_JSON_PATH:", repr(json_input))
    elif not lca_token_env:
        print("Set LCA_ACCESS_TOKEN env to your LCA API token.")
    else:
        result = process_bom_json(
            json_input,
            lca_token_env,
            nps_auth=nps_auth_env,
            lca_base_url=os.getenv("LCA_DOMAIN", "").strip() or None,
            nps_base_url=os.getenv("NPS_BASE_URL", "").strip() or None,
        )
        out_path = os.getenv("OUTPUT_JSON_PATH")
        if not out_path:
            base, _ = os.path.splitext(os.path.basename(json_input))
            out_dir = os.path.dirname(json_input) or "."
            out_path = os.path.join(out_dir, f"{base}.trees.json")
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"Saved output JSON to: {out_path}")
