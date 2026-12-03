"""
IntelNLP Studio - Dynamic MongoDB Connector & Real NLP Inference Backend
Powered by FastAPI, PyMongo, spaCy (en_core_web_sm), and VADER Sentiment.
"""

import os
import time
import re
import logging
import json
import math
from collections.abc import Mapping
from typing import List, Optional, Dict, Any, Literal
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError
from bson import ObjectId
from bson import json_util

# Real NLP Libraries
import spacy
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
from nlp_engine.domain_classifier import classify_domain, DEFAULT_DOMAINS, DEFAULT_THRESHOLD
from nlp_engine.emotion_detector import detect_emotions
from db.schema_detector import (
    discover_collection_schema,
    extract_text_from_doc,
    get_nested_value,
    serialize_bson,
)
from db.mongo_manager import (
    MongoClientManager,
    MongoManagerError,
    diagnostic_for_exception,
)
from db.schema_discovery import discover_schema, select_best_text_field
from db.text_extraction import extract_text_field

print("Loading real spaCy (en_core_web_sm) and VADER sentiment models...")
logger = logging.getLogger(__name__)
SPACY_MODEL_LOADED = True
try:
    nlp = spacy.load("en_core_web_sm")
    print("spaCy model loaded successfully.")
except Exception as e:
    print(f"Warning: could not load en_core_web_sm ({e}), creating blank English pipeline.")
    nlp = spacy.blank("en")
    nlp.add_pipe("sentencizer")
    SPACY_MODEL_LOADED = False

sia = SentimentIntensityAnalyzer()
print("VADER sentiment analyzer initialized.")

app = FastAPI(
    title="IntelNLP Dynamic MongoDB Connector & NLP Inference API",
    description="Backend API connecting to MongoDB and executing real spaCy + VADER NLP models",
    version="3.5.0"
)
mongo_manager = MongoClientManager()
app.router.add_event_handler("shutdown", mongo_manager.close_all)

# Enable CORS for Vite frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_mongo_client(uri: str) -> MongoClient:
    return mongo_manager.get_client(uri)


def _mongo_http_exception(exc: Exception, uri: str) -> HTTPException:
    if isinstance(exc, MongoManagerError):
        return HTTPException(status_code=exc.status_code, detail=exc.as_dict())

    if isinstance(exc, PyMongoError):
        mongo_manager.invalidate(uri)
        code = "mongo_operation_failed"
        message = "MongoDB could not complete the requested operation."
        status_code = 503
    else:
        code = "mongo_request_failed"
        message = "The MongoDB request could not be completed."
        status_code = 500

    return HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "message": message,
            "diagnostic": diagnostic_for_exception(exc, uri),
        },
    )


class ConnectRequest(BaseModel):
    uri: str


class CollectionsRequest(BaseModel):
    uri: str
    database: str


class QueryDataRequest(BaseModel):
    uri: str
    database: str
    collection: str
    sampleSize: Optional[int] = 25
    samplingMethod: str = "random"
    searchQuery: Optional[str] = ""
    textField: Optional[str] = ""
    textFieldMode: Literal["auto", "manual"] = "auto"


class PipelineRunRequest(BaseModel):
    documents: List[Dict[str, Any]]
    pipeline: Dict[str, Any]
    targetTopic: Optional[str] = "Regional Security & Geopolitical Stability"


@app.get("/api/health")
def health_check():
    return {
        "ok": True,
        "status": "online",
        "service": "IntelNLP Dynamic MongoDB Connector & Real NLP Inference",
        "models": {
            "ner": (
                "spaCy en_core_web_sm (v3.8.0)"
                if SPACY_MODEL_LOADED
                else "spaCy blank English fallback (NER unavailable)"
            ),
            "sentiment": "VADER Lexicon Intensity Analyzer (v3.3.2)"
        },
        "version": "3.5.0"
    }


@app.post("/api/mongo/connect")
def connect_and_discover(req: ConnectRequest):
    """
    Connects to the MongoDB instance using the provided link (URI)
    and lists all accessible databases.
    """
    try:
        client = get_mongo_client(req.uri)
        databases = client.list_database_names()
        db_summaries = []
        for db_name in databases:
            try:
                db = client[db_name]
                colls = db.list_collection_names()
                db_summaries.append({
                    "name": db_name,
                    "collectionsCount": len(colls),
                    "isSystem": db_name in ["admin", "config", "local"]
                })
            except OperationFailure as exc:
                if exc.code != 13:
                    raise
                db_summaries.append({
                    "name": db_name,
                    "collectionsCount": 0,
                    "isSystem": True
                })

        user_dbs = [d for d in db_summaries if not d["isSystem"]]
        default_db = user_dbs[0]["name"] if user_dbs else (db_summaries[0]["name"] if db_summaries else "test")

        return {
            "ok": True,
            "connected": True,
            "message": f"Successfully connected to MongoDB ({len(databases)} databases found)",
            "databases": db_summaries,
            "defaultDatabase": default_db
        }
    except Exception as exc:
        raise _mongo_http_exception(exc, req.uri) from None


@app.post("/api/mongo/collections")
def list_collections(req: CollectionsRequest):
    """
    Lists all collections in the selected database with document counts,
    estimated size, and detected field schema.
    """
    try:
        client = get_mongo_client(req.uri)
        db = client[req.database]
        collection_names = db.list_collection_names()
        collections_info = []

        for name in collection_names:
            coll = db[name]
            try:
                count = coll.count_documents({})
            except OperationFailure as exc:
                if exc.code != 13:
                    raise
                count = coll.estimated_document_count()

            sample_documents = list(coll.aggregate([{"$sample": {"size": 15}}]))
            field_metadata = discover_schema(sample_documents)
            field_paths = [field["path"] for field in field_metadata]
            detected_text_field = select_best_text_field(field_metadata)

            collections_info.append({
                "name": name,
                "documentCount": count,
                "detectedTextField": detected_text_field,
                "fields": field_paths[:12],
                "sampledDocumentCount": len(sample_documents),
                "fieldMetadata": field_metadata,
                "sizeBytes": count * 1500,
            })

        return {
            "ok": True,
            "database": req.database,
            "collections": collections_info
        }
    except Exception as exc:
        raise _mongo_http_exception(exc, req.uri) from None


def _serialize_mongo_value(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _serialize_mongo_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_mongo_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return json.loads(json_util.dumps(value))
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return json.loads(json_util.dumps(value))


@app.post("/api/mongo/query")
def query_documents(req: QueryDataRequest):
    """
    Queries real documents from the selected collection with sampling strategy,
    sample size limit, and optional keyword search.
    """
    try:
        if req.samplingMethod not in {"random", "first_n", "recent"}:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "unsupported_sampling_method",
                    "message": "Sampling method must be random, first_n, or recent.",
                },
            )
        client = get_mongo_client(req.uri)
        db = client[req.database]
        coll = db[req.collection]

        total_count = coll.count_documents({})
        sample_size = max(1, min(req.sampleSize or 25, 500))
        if req.textFieldMode == "manual":
            resolved_text_field = req.textField or ""
        else:
            schema_sample = list(coll.aggregate([{"$sample": {"size": 15}}]))
            schema_fields = discover_schema(schema_sample)
            resolved_text_field = select_best_text_field(schema_fields)

        filter_query = {}
        no_text_field_match = False
        if req.searchQuery and req.searchQuery.strip():
            query_text = re.escape(req.searchQuery.strip())
            if resolved_text_field:
                filter_query[resolved_text_field] = {
                    "$regex": query_text,
                    "$options": "i",
                }
            else:
                no_text_field_match = True

        raw_docs = []

        if no_text_field_match:
            raw_docs = []
        elif req.samplingMethod == "random" and not filter_query:
            pipeline = [{"$sample": {"size": sample_size}}]
            cursor = coll.aggregate(pipeline)
            raw_docs = list(cursor)
        elif req.samplingMethod == "recent":
            cursor = coll.find(filter_query).sort("_id", -1).limit(sample_size)
            raw_docs = list(cursor)
        else:
            cursor = coll.find(filter_query).limit(sample_size)
            raw_docs = list(cursor)

        standardized_docs = []
        for doc in raw_docs:
            doc_id = str(doc.get("_id", ""))

            text_val = extract_text_field(doc, resolved_text_field)

            title_val = doc.get("title") or get_nested_value(doc, "raw_payload.title") or doc.get("system_name") or (text_val[:60] + "..." if len(text_val) > 60 else text_val)
            source_val = doc.get("source") or doc.get("source_name") or doc.get("platform") or doc.get("channel") or doc.get("company_developer") or doc.get("username") or "MongoDB Intercept"
            source_type = doc.get("sourceType") or doc.get("domain") or doc.get("type") or doc.get("class_type") or "news"
            timestamp_val = str(doc.get("timestamp") or doc.get("createdAt") or doc.get("date") or get_nested_value(doc, "raw_payload.published_date") or "") or time.strftime("%Y-%m-%dT%H:%M:%SZ")
            language_value = doc.get("language") or doc.get("lang") or "en"

            serializable_raw = _serialize_mongo_value(doc)

            standardized_docs.append({
                "_id": doc_id,
                "source": str(source_val),
                "sourceType": str(source_type),
                "timestamp": timestamp_val,
                "title": str(title_val) if title_val else None,
                "text": text_val,
                "language": (
                    language_value
                    if isinstance(language_value, str)
                    else str(language_value) if language_value is not None else "en"
                ),
                "rawMongo": serializable_raw,
                "metadata": {
                    "rawTokens": len(text_val.split()),
                    "verified": bool(doc.get("verified", True)),
                    "collection": req.collection,
                    "database": req.database,
                    "textField": resolved_text_field or None,
                    "textFieldMode": req.textFieldMode,
                }
            })

        return {
            "ok": True,
            "database": req.database,
            "collection": req.collection,
            "totalInCollection": total_count,
            "matchingCount": len(standardized_docs),
            "documents": standardized_docs
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise _mongo_http_exception(exc, req.uri) from None


@app.post("/api/pipeline/run")
def execute_pipeline(req: PipelineRunRequest):
    """
    Executes real spaCy NER, VADER Sentiment analysis, and Extractive SITREP summarization
    on the chosen MongoDB documents adhering to the Phase A standard schema.
    """
    job_id = f"job-{int(time.time())}"
    documents = req.documents
    for index, doc in enumerate(documents):
        text_value = doc.get("text", "")
        if text_value is not None and not isinstance(text_value, str):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "invalid_document_text",
                    "message": "A document text value must be a string or null.",
                    "documentIndex": index,
                },
            )
    stages = req.pipeline.get("stages", [])
    active_stages = [s for s in stages if s.get("enabled", True)]
    active_task_ids = {s.get("taskId") for s in active_stages}

    results = []
    total_latency = 0
    pos_count, neu_count, neg_count = 0, 0, 0
    entity_map = {}
    domain_distribution: Dict[str, int] = {}
    flagged_count = 0

    run_domain = "domain_classification" in active_task_ids
    run_emotion = "emotion_analysis" in active_task_ids
    domain_stage = next((s for s in active_stages if s.get("taskId") == "domain_classification"), None)
    domain_params = domain_stage.get("parameters", {}) if domain_stage else {}
    domain_threshold = float(domain_params.get("confidenceThreshold", DEFAULT_THRESHOLD))
    custom_domains = domain_params.get("candidateLabels") or None
    domain_model_used = None
    emotion_model_used = None

    for doc in documents:
        text_value = doc.get("text")
        text = "" if text_value is None else text_value
        start_t = time.time()
        
        # Real spaCy document processing
        try:
            spacy_doc = nlp(text)
        except Exception:
            logger.exception("spaCy processing failed for document index %s", len(results))
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "nlp_processing_failed",
                    "message": "The spaCy NLP model could not process this request.",
                    "documentIndex": len(results),
                },
            ) from None

        # -------------------------------------------------------------------------
        # A1. Real Named Entity Recognition (spaCy en_core_web_sm)
        # -------------------------------------------------------------------------
        entities = []
        if "ner" in active_task_ids or not active_task_ids:
            seen_spans = set()
            for ent in spacy_doc.ents:
                raw_label = ent.label_
                # Map to required standard schema: GPE & LOC -> LOCATION, ORG -> ORGANIZATION
                if raw_label in ["GPE", "LOC"]:
                    std_label = "LOCATION"
                elif raw_label == "ORG":
                    std_label = "ORGANIZATION"
                elif raw_label == "PERSON":
                    std_label = "PERSON"
                elif raw_label in ["PRODUCT", "WORK_OF_ART"]:
                    std_label = "PRODUCT"
                elif raw_label == "EVENT":
                    std_label = "EVENT"
                else:
                    std_label = raw_label

                span_key = (ent.start_char, ent.end_char)
                if span_key not in seen_spans:
                    seen_spans.add(span_key)
                    # Adhere strictly to Required Schema (no fabricated confidence scores)
                    entities.append({
                        "text": ent.text,
                        "label": std_label,
                        "source_label": raw_label,
                        "start": ent.start_char,
                        "end": ent.end_char,
                        "category": std_label  # Backward-compatibility alias
                    })
                    entity_map[ent.text] = entity_map.get(ent.text, 0) + 1

        # -------------------------------------------------------------------------
        # A2. Real VADER Sentiment Analysis
        # -------------------------------------------------------------------------
        vader_res = sia.polarity_scores(text)
        compound = round(vader_res["compound"], 4)
        pos = round(vader_res["pos"], 4)
        neg = round(vader_res["neg"], 4)
        neu = round(vader_res["neu"], 4)

        # Standard VADER compound thresholds: >= 0.05 positive, <= -0.05 negative, else neutral
        if compound >= 0.05:
            sentiment_label = "positive"
            pos_count += 1
        elif compound <= -0.05:
            sentiment_label = "negative"
            neg_count += 1
        else:
            sentiment_label = "neutral"
            neu_count += 1

        vader_output = {
            "pos": pos,
            "neg": neg,
            "neu": neu,
            "compound": compound,
            "label": sentiment_label
        }

        # -------------------------------------------------------------------------
        # A3. Real Extractive SITREP Summarization (Sentence segmentation with traceability)
        # -------------------------------------------------------------------------
        sentence_spans = []
        for idx, sent in enumerate(spacy_doc.sents):
            s_text = sent.text.strip()
            if len(s_text) > 10:
                sentence_spans.append({
                    "sentence_idx": idx,
                    "text": s_text,
                    "start": sent.start_char,
                    "end": sent.end_char
                })

        if len(sentence_spans) >= 3:
            selected_bullets = [sentence_spans[0], sentence_spans[len(sentence_spans)//2], sentence_spans[-1]]
        elif sentence_spans:
            selected_bullets = sentence_spans[:3]
        else:
            selected_bullets = [{
                "sentence_idx": 0,
                "text": text[:150],
                "start": 0,
                "end": min(len(text), 150)
            }]

        bullet_texts = [b["text"] for b in selected_bullets]
        summary_output = {
            "type": "extractive",
            "bulletPoints": bullet_texts,
            "bulletsWithTraceability": selected_bullets,
            "tldr": bullet_texts[0] if bullet_texts else text[:120]
        }

        # -------------------------------------------------------------------------
        # Keyphrase Extraction (spaCy noun chunks)
        # -------------------------------------------------------------------------
        keyphrases = []
        seen_phrases = set()
        if nlp.has_pipe("parser"):
            for chunk in spacy_doc.noun_chunks:
                clean_chunk = chunk.text.strip()
                norm_phrase = " ".join(clean_chunk.split()).lower()
                if len(clean_chunk.split()) > 1 and norm_phrase not in seen_phrases and not chunk.root.is_stop:
                    seen_phrases.add(norm_phrase)
                    keyphrases.append({"phrase": clean_chunk})
                    if len(keyphrases) >= 5:
                        break

        if not keyphrases:
            keyphrases = [{"phrase": "Intelligence Intercept"}]

        # -------------------------------------------------------------------------
        # B1. Real Domain Classification (Zero-Shot NLI)
        # -------------------------------------------------------------------------
        domain_output = None
        if run_domain:
            try:
                domain_output = classify_domain(
                    text,
                    candidate_labels=custom_domains,
                    threshold=domain_threshold,
                )
            except Exception:
                logger.exception("Domain classification failed for document index %s", len(results))
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "domain_model_unavailable",
                        "message": "The domain-classification model could not process this request.",
                        "documentIndex": len(results),
                    },
                ) from None
            dom_label = domain_output["domain"]
            domain_distribution[dom_label] = domain_distribution.get(dom_label, 0) + 1
            if not domain_model_used:
                domain_model_used = domain_output.get("model")

        # -------------------------------------------------------------------------
        # D1. Real Emotion Detection (Pretrained Transformer)
        # -------------------------------------------------------------------------
        emotion_output = None
        if run_emotion:
            try:
                emotion_output = detect_emotions(text)
                if not emotion_model_used and emotion_output.get("model"):
                    emotion_model_used = emotion_output.get("model")
            except Exception as exc:
                logger.warning("Emotion detection failed for document index %s: %s", len(results), exc)

        # Elapsed processing latency
        elapsed_ms = int((time.time() - start_t) * 1000)
        total_latency += elapsed_ms

        perception_obj: Dict[str, Any] = {
            "sentiment": sentiment_label.upper(),
            "polarityScore": compound,
            "subjectivityScore": round(1.0 - neu, 4),
            "vader": vader_output,
        }
        if emotion_output is not None:
            perception_obj["emotions"] = emotion_output["emotions"]

        record_obj: Dict[str, Any] = {
            "docId": doc.get("_id", f"doc-{len(results)}"),
            "originalDoc": doc,
            "cleanedText": text,
            "language": doc.get("language", "en"),
            "entities": entities,
            "perception": perception_obj,
            "keyphrases": keyphrases,
            "summary": summary_output,
            "processingTimeMs": elapsed_ms,
            "humanValidation": {
                "status": "pending"
            }
        }
        if domain_output is not None:
            record_obj["domain"] = domain_output

        results.append(record_obj)

    top_entities = [{"name": k, "category": "ENTITY", "count": v} for k, v in sorted(entity_map.items(), key=lambda x: x[1], reverse=True)[:8]]

    models_used = {
        "ner": "spaCy en_core_web_sm (v3.8.0)",
        "sentiment": "VADER Lexicon Intensity Analyzer (v3.3.2)",
        "summarization": "spaCy Sentence Segmenter (Extractive SITREP)"
    }
    if domain_model_used:
        models_used["domain_classification"] = domain_model_used
    if emotion_model_used:
        models_used["emotion_analysis"] = emotion_model_used

    output_data = {
        "jobId": job_id,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "totalRecords": len(results),
        "records": results,
        "modelsUsed": models_used,
        "stats": {
            "sentimentDistribution": {
                "positive": pos_count,
                "neutral": neu_count,
                "negative": neg_count
            },
            "domainDistribution": domain_distribution,
            "topEntities": top_entities,
            "topTopics": [],
            "flaggedCount": flagged_count,
            "avgLatencyMs": int(total_latency / max(1, len(results)))
        }
    }

    return {
        "ok": True,
        "jobId": job_id,
        "status": "COMPLETED",
        "totalProcessed": len(results),
        "output": output_data
    }


if __name__ == "__main__":
    import uvicorn
    print("Starting IntelNLP Dynamic MongoDB Connector & spaCy/VADER NLP Server on http://localhost:8000...")
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=False)
