import os
os.environ['PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION'] = 'python'
import json
import logging
import hashlib
from typing import List, Dict, Any, Optional

import numpy as np
from dotenv import load_dotenv
load_dotenv()

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

CONFIG = {
    'batch_size_db': 32,
    'batch_size_query': 8,
    'top_k_matches': 3,
    'min_similarity_threshold': 0.12,
}


def print_status(msg: str):
    print(f"OPTION3_TFIDF: {msg}")
    logger.info(msg)


def compute_data_hash(library_data: List[Dict[str, Any]]) -> str:
    try:
        return hashlib.md5(json.dumps(library_data, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    except Exception:
        return str(hash(str(library_data)))


def prepare_text_from_record(item: Dict[str, Any]) -> Optional[str]:
    try:
        if not isinstance(item, dict):
            return None
        raw_materials = item.get("rawMaterials", [])
        if isinstance(raw_materials, list):
            raw_mats = " ".join([
                (rm.get("rawMaterial_name") or "").strip()
                for rm in raw_materials
                if isinstance(rm, dict) and (rm.get("rawMaterial_name") or "").strip()
            ])
        else:
            raw_mats = ""

        component_name = (item.get('componentTemplate_name') or '').strip()
        component_type = (item.get('componentType_name') or '').strip()
        component_description = (item.get('componentTemplate_description') or '').strip()

        text_parts = [component_name, raw_mats, component_type, component_description]
        text = " ".join(part for part in text_parts if part).strip()
        if text:
            return normalize_text(text)
        return None
    except Exception as e:
        logger.warning(f"prepare_text_from_record error: {e}")
        return None


def prepare_query_text(component: Dict[str, Any]) -> str:
    name = str(component.get('Component_name', '') or component.get('component_name', '')).strip()
    composition = str(component.get('Component_composition', '') or component.get('component_composition', '')).strip()
    comp_type = str(component.get('Component_type', '') or component.get('component_type', '')).strip()
    supplier = str(component.get('Component_supplier', '') or component.get('component_supplier', '')).strip()
    code = str(component.get('Component_code', '') or component.get('component_code', '')).strip()

    attrs = []
    lname = name.lower()
    if 'jacquard' in lname:
        attrs.append('jacquard')
    if 'woven' in lname:
        attrs.append('woven')
    if 'knit' in lname:
        attrs.append('knit')

    meta_parts = []
    if comp_type:
        meta_parts.append(f"TYPE: {comp_type}")
    if composition:
        meta_parts.append(f"COMPOSITION: {composition}")
    if attrs:
        meta_parts.append(f"ATTR: {' '.join(attrs)}")
    if code:
        meta_parts.append(f"CODE: {code}")

    meta = "; ".join(meta_parts)
    text_parts = [meta, name, composition, comp_type, supplier, code]
    combined = " ".join(part for part in text_parts if part).strip()
    return normalize_text(combined)


def normalize_text(s: str) -> str:
    if not s:
        return ""
    s = s.lower()
    s = __import__('re').sub(r"[^0-9a-z ]+", " ", s)
    s = __import__('re').sub(r"\s+", " ", s).strip()
    return s


class TfidfMatcher:
    def __init__(self):
        # Use lightweight TF-IDF style vectorizer as primary embedding method
        self.cache = {"data_hash": None, "embeddings": None, "id_to_record": None, 'vocab': None}

    def encode_texts(self, texts: List[str], batch_size: int) -> np.ndarray:
        # Simple TF-IDF vectorization implemented in pure numpy
        if self.cache.get('vocab') is None:
            vocab = {}
            for t in texts:
                for tok in t.split():
                    if tok not in vocab:
                        vocab[tok] = len(vocab)
            self.cache['vocab'] = vocab
        vocab = self.cache['vocab']
        rows = []
        for t in texts:
            vec = np.zeros(len(vocab), dtype=np.float32)
            for tok in t.split():
                if tok in vocab:
                    vec[vocab[tok]] += 1.0
            norm = np.linalg.norm(vec)
            if norm > 0:
                vec = vec / norm
            rows.append(vec)
        return np.vstack(rows) if rows else np.zeros((0, len(vocab)), dtype=np.float32)

    def build_index(self, library_data: List[Dict[str, Any]]):
        data_hash = compute_data_hash(library_data)
        if self.cache['data_hash'] == data_hash and self.cache['embeddings'] is not None:
            return self.cache['embeddings'], self.cache['id_to_record']

        texts = []
        idmap = {}
        for item in library_data:
            t = prepare_text_from_record(item)
            if t:
                idmap[len(texts)] = item
                texts.append(t)

        if not texts:
            raise ValueError('No valid texts to encode')
        emb = self.encode_texts(texts, CONFIG['batch_size_db']).astype('float32')
        self.cache.update({'data_hash': data_hash, 'embeddings': emb, 'id_to_record': idmap})
        return emb, idmap

    def search(self, db_emb: np.ndarray, queries: List[str], k: int):
        qemb = self.encode_texts(queries, CONFIG['batch_size_query']).astype('float32')
        if db_emb.size == 0 or qemb.size == 0:
            return np.zeros((len(queries), k), dtype=np.float32), -np.ones((len(queries), k), dtype=np.int64)
        scores = np.matmul(qemb, db_emb.T)
        indices = np.argsort(-scores, axis=1)[:, :k]
        top_scores = np.take_along_axis(scores, indices, axis=1)
        return top_scores, indices


def process_tfidf_results(input_components: List[Dict[str, Any]], scores: np.ndarray, indices: np.ndarray, id_to_record: Dict) -> List[Dict[str, Any]]:
    results = []
    for i, comp in enumerate(input_components):
        qr = {"extracted": comp, "matched_with": [], "selected": None, "match_status": "", "comments": ""}
        for j in range(indices.shape[1]):
            idx = int(indices[i, j])
            sc = float(scores[i, j])
            if idx >= 0 and idx in id_to_record:
                # Make a defensive copy of the library record and normalize supplier info
                raw_rec = id_to_record[idx]
                rec = raw_rec.copy() if isinstance(raw_rec, dict) else {"record": raw_rec}

                # Try to extract supplier id and name from common fields
                supplier_id = None
                supplier_name = None
                # common candidate keys
                if isinstance(raw_rec, dict):
                    # Extract supplier id/name defensively. Parenthesize conditional
                    # expression to avoid ambiguous binding with `or` operators.
                    supplier_id = raw_rec.get('supplier_id') or raw_rec.get('supplierId') or (
                        raw_rec.get('supplier').get('id') if isinstance(raw_rec.get('supplier'), dict) else raw_rec.get('supplier')
                    )
                    supplier_name = raw_rec.get('supplier_name') or (
                        raw_rec.get('supplier').get('name') if isinstance(raw_rec.get('supplier'), dict) else None
                    )

                # Normalize to strings where appropriate
                try:
                    if supplier_id is not None:
                        supplier_id = str(supplier_id)
                except Exception:
                    supplier_id = None

                if not supplier_name:
                    # fallback to any reasonable name fields
                    if isinstance(raw_rec, dict):
                        supplier_name = raw_rec.get('name') or raw_rec.get('componentTemplate_name') or raw_rec.get('componentTemplate_description')

                # Attach supplier metadata to the returned match record so downstream code can fetch facilities
                if supplier_id:
                    rec['supplier_id'] = supplier_id
                if supplier_name:
                    rec['supplier_name'] = supplier_name

                # Ensure a supplier object exists for compatibility
                if 'supplier' not in rec or not isinstance(rec.get('supplier'), dict):
                    rec['supplier'] = {'id': rec.get('supplier_id'), 'name': rec.get('supplier_name')}

                # Add matching metadata and a source tag so downstream code can
                # reliably detect where the match came from. Keep scores as 0..1 floats.
                rec.update({
                    'match_score': float(sc),
                    'similarity_score': float(sc),
                    'match_rank': j + 1,
                    'match_source': 'GREENSTORY_LIBRARY'
                })
                qr['matched_with'].append(rec)
            else:
                qr['matched_with'].append({'message': 'No valid match', 'match_rank': j + 1})
    # Decide whether the top match is strong enough to be considered a selection.
        top_item = qr['matched_with'][0] if (qr['matched_with'] and isinstance(qr['matched_with'][0], dict)) else None
        top_score = None
        try:
            if top_item is not None:
                top_score = float(top_item.get('match_score') if top_item.get('match_score') is not None else top_item.get('similarity_score', 0.0))
        except Exception:
            top_score = 0.0

        # Only accept a selected match when the top score is > 0 and exceeds configured threshold.
        min_thresh = CONFIG.get('min_similarity_threshold', 0.0)
        if top_item and isinstance(top_item, dict) and top_score is not None and top_score > 0.0 and top_score >= min_thresh:
            # Preserve scores on selected for downstream processing. Also provide a
            # component-level match_status object compatible with the rest of the app.
            sel = top_item.copy()
            sel.setdefault('match_score', float(top_score))
            sel.setdefault('similarity_score', float(top_score))
            sel.setdefault('match_source', 'GREENSTORY_LIBRARY')
            qr['selected'] = sel
            qr['match_status'] = {'match_status': 'GREENSTORY_LIBRARY', 'percentage': round(float(top_score), 4)}
            logger.debug(f"GS Matcher: Accepted top match for component {i} (score={top_score:.4f})")
        else:
            # Suppress weak/no matches so downstream flows (fuzzy fallback) treat this as No Match.
            qr['match_status'] = {'match_status': 'No Match Found', 'percentage': 0.0}
            if top_item is not None:
                logger.debug(f"GS Matcher: Suppressed weak top match (score={top_score}) for component index {i}; threshold={min_thresh}")
        results.append(qr)
    return results


def match_components_with_gs_library(input_components: List[Dict[str, Any]],
                                     library_data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    matcher = TfidfMatcher()
    queries = [prepare_query_text(c) for c in input_components]

    logger.info(f"GS Matcher: Running match for {len(input_components)} components against {len(library_data or [])} library records")
    logger.debug(f"GS Matcher: sample query[0]: {queries[0] if queries else None}")

    try:
        db_emb, idmap = matcher.build_index(library_data)
        logger.info(f"GS Matcher: Built index with {db_emb.shape[0]} entries and vocab size {getattr(matcher.cache.get('vocab'), '__len__', lambda: 0)()}")
        scores, indices = matcher.search(db_emb, queries, CONFIG['top_k_matches'])
        logger.info(f"GS Matcher: search completed (scores shape: {scores.shape}, indices shape: {indices.shape})")
        gs_results = process_tfidf_results(input_components, scores, indices, idmap)
        logger.info(f"GS Matcher: Processed results for {len(gs_results)} components")
    except Exception as e:
        logger.exception(f"GS TFIDF error: {e}")
        gs_results = [{"extracted": c, "matched_with": [], "selected": None, "match_status": 'No Match Found', "comments": str(e)} for c in input_components]

    return gs_results