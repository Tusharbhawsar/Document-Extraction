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

"""
TFIDF-based component matching for Client Library data.

FIXED (2025-10-23): 
- Now handles nested API response structures (rawMaterial.name, componentType.name)
- Supports multiple field naming conventions with fallbacks
- Provides detailed diagnostics for failed extraction
- Gracefully handles empty library data without crashing
"""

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
        
        # Extract raw materials - handle nested structure (rawMaterial.name or rawMaterial_name)
        raw_materials = item.get("rawMaterials", [])
        raw_mats_list = []
        if isinstance(raw_materials, list):
            for rm in raw_materials:
                if isinstance(rm, dict):
                    # Try nested structure first: rawMaterial.name
                    if isinstance(rm.get("rawMaterial"), dict):
                        mat_name = (rm.get("rawMaterial", {}).get("name") or "").strip()
                        if mat_name:
                            raw_mats_list.append(mat_name)
                    # Fallback to flat structure: rawMaterial_name
                    else:
                        mat_name = (rm.get("rawMaterial_name") or "").strip()
                        if mat_name:
                            raw_mats_list.append(mat_name)
        raw_mats = " ".join(raw_mats_list)

        # Primary field extraction (original structure)
        component_name = (item.get('componentTemplate_name') or '').strip()
        component_type = (item.get('componentType_name') or '').strip()
        component_description = (item.get('componentTemplate_description') or '').strip()

        # Fallback field extraction (alternative structure) - try common variations
        if not component_name:
            component_name = (item.get('component_name') or item.get('name') or 
                            item.get('Component_name') or item.get('internal_name') or 
                            item.get('public_name') or '').strip()
        if not component_type:
            # Handle nested componentType structure (componentType.name or componentType_name)
            if isinstance(item.get("componentType"), dict):
                component_type = (item.get("componentType", {}).get("name") or "").strip()
            else:
                component_type = (item.get('component_type') or item.get('type') or 
                                item.get('Component_type') or '').strip()
        if not component_description:
            component_description = (item.get('component_description') or item.get('description') or 
                                    item.get('Component_description') or '').strip()
        
        # Additional fallback fields
        component_code = (item.get('component_code') or item.get('code') or 
                         item.get('sku') or item.get('internal_code') or '').strip()
        supplier_info = (item.get('supplier_name') or item.get('gsm_supplier_info') or '').strip()
        if isinstance(supplier_info, dict):
            supplier_info = (supplier_info.get('name') or '').strip()

        text_parts = [component_name, raw_mats, component_type, component_description, component_code, supplier_info]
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
        invalid_items = []
        sample_valid_texts = []
        
        for idx, item in enumerate(library_data):
            t = prepare_text_from_record(item)
            if t:
                idmap[len(texts)] = item
                texts.append(t)
                # Collect first 3 valid texts as samples for debugging
                if len(sample_valid_texts) < 3:
                    sample_valid_texts.append({
                        'extracted_text': t,
                        'component_name': item.get('internal_name') or item.get('public_name'),
                        'raw_materials': [rm.get('rawMaterial', {}).get('name') if isinstance(rm.get('rawMaterial'), dict) else rm.get('rawMaterial_name') for rm in item.get('rawMaterials', [])]
                    })
            else:
                invalid_items.append({
                    'index': idx,
                    'keys': list(item.keys()) if isinstance(item, dict) else type(item).__name__,
                    'name': item.get('internal_name') or item.get('public_name') if isinstance(item, dict) else 'N/A',
                    'sample': str(item)[:100] if isinstance(item, dict) else str(item)[:100]
                })

        if not texts:
            logger.error(f"No valid texts extracted from {len(library_data)} library records")
            if invalid_items and len(invalid_items) <= 5:
                logger.error(f"Sample invalid records: {invalid_items}")
            raise ValueError(f'No valid texts to encode from {len(library_data)} records')
        
        logger.info(f"Successfully extracted text from {len(texts)} / {len(library_data)} library records")
        if invalid_items:
            logger.warning(f"Skipped {len(invalid_items)} records due to missing required fields")
        if sample_valid_texts:
            logger.info(f"Sample valid extracted texts: {sample_valid_texts}")
        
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
                raw_rec = id_to_record[idx]
                rec = raw_rec.copy() if isinstance(raw_rec, dict) else {"record": raw_rec}

                # Try to extract supplier id and name for downstream facility enrichment
                supplier_id = None
                supplier_name = None
                if isinstance(raw_rec, dict):
                    supplier_id = raw_rec.get('supplier_id') or raw_rec.get('supplierId') or (raw_rec.get('supplier').get('id') if isinstance(raw_rec.get('supplier'), dict) else raw_rec.get('supplier'))
                    supplier_name = raw_rec.get('supplier_name') or (raw_rec.get('supplier').get('name') if isinstance(raw_rec.get('supplier'), dict) else None)

                try:
                    if supplier_id is not None:
                        supplier_id = str(supplier_id)
                except Exception:
                    supplier_id = None

                if not supplier_name and isinstance(raw_rec, dict):
                    supplier_name = raw_rec.get('name') or raw_rec.get('componentTemplate_name')

                if supplier_id:
                    rec['supplier_id'] = supplier_id
                if supplier_name:
                    rec['supplier_name'] = supplier_name

                if 'supplier' not in rec or not isinstance(rec.get('supplier'), dict):
                    rec['supplier'] = {'id': rec.get('supplier_id'), 'name': rec.get('supplier_name')}

                # Preserve numeric scores and annotate the source as client library
                rec.update({
                    'match_score': float(sc),
                    'similarity_score': float(sc),
                    'match_rank': j + 1,
                    'match_source': 'CLIENT_LIBRARY'
                })
                qr['matched_with'].append(rec)
            else:
                qr['matched_with'].append({'message': 'No valid match', 'match_rank': j + 1})
        # If top match exists and has a numeric score, set selected with structured match_status
        if qr['matched_with'] and isinstance(qr['matched_with'][0], dict) and isinstance(qr['matched_with'][0].get('match_score'), (int, float)):
            top = qr['matched_with'][0].copy()
            top.setdefault('match_source', 'CLIENT_LIBRARY')
            qr['selected'] = top
            qr['match_status'] = {'match_status': 'CLIENT_LIBRARY', 'percentage': round(float(top.get('match_score', 0.0)), 4)}
        else:
            qr['match_status'] = {'match_status': 'No Match Found', 'percentage': 0.0}
        results.append(qr)
    return results


async def match_components_with_client_library(input_components: List[Dict[str, Any]],
                                               library_data: List[Dict[str, Any]],
                                               request_headers: dict = None) -> List[Dict[str, Any]]:
    """
    Client Library TF-IDF based component matching.
    Uses original client library matcher to find matching components.
    """
    matcher = TfidfMatcher()
    queries = [prepare_query_text(c) for c in input_components]
    
    if not library_data:
        logger.warning("Client Library: Empty library_data provided")
        return [{"extracted": c, "matched_with": [], "selected": None, "match_status": {'match_status': 'No Match Found', "percentage": 0.0}, "comments": "Empty library"} for c in input_components]
    
    logger.info(f"Client Matcher: Running match for {len(input_components)} components against {len(library_data)} library records")
    try:
        db_emb, idmap = matcher.build_index(library_data)
        scores, indices = matcher.search(db_emb, queries, CONFIG['top_k_matches'])
        client_results = process_tfidf_results(input_components, scores, indices, idmap)
    except Exception as e:
        logger.exception(f"Client TFIDF error: {e}")
        client_results = [{"extracted": c, "matched_with": [], "selected": None, "match_status": {'match_status': 'No Match Found', "percentage": 0.0}, "comments": str(e)} for c in input_components]
    
    return client_results
