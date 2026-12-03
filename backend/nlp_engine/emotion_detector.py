"""
Phase D — Real Emotion Detection Module
======================================
Uses a genuine pretrained HuggingFace transformer model:
  Model: j-hartmann/emotion-english-distilroberta-base
  Labels: anger, disgust, fear, joy, neutral, sadness, surprise

Thread-safe lazy loading, CPU-friendly, no fake heuristics.
"""

from __future__ import annotations
import threading
from typing import Dict, List

_emotion_pipeline = None
_model_name: str = ""
_lock = threading.Lock()

_PREFERRED_EMOTION_MODELS = [
    "j-hartmann/emotion-english-distilroberta-base",
    "bhadresh-savani/distilbert-base-uncased-emotion",
]


def _load_emotion_model() -> tuple:
    global _emotion_pipeline, _model_name
    if _emotion_pipeline is not None:
        return _emotion_pipeline, _model_name

    with _lock:
        if _emotion_pipeline is not None:
            return _emotion_pipeline, _model_name

        from transformers import pipeline as hf_pipeline

        last_err = None
        for model in _PREFERRED_EMOTION_MODELS:
            try:
                print(f"[EmotionDetector] Loading model: {model}")
                clf = hf_pipeline(
                    "text-classification",
                    model=model,
                    top_k=None,
                    device=-1,
                    framework="pt",
                )
                _emotion_pipeline = clf
                _model_name = model
                print(f"[EmotionDetector] Model loaded successfully: {model}")
                return _emotion_pipeline, _model_name
            except Exception as e:
                last_err = e
                print(f"[EmotionDetector] Could not load {model}: {e}")
                continue

        raise RuntimeError(f"[EmotionDetector] All emotion models failed: {last_err}")


def detect_emotions(text: str) -> Dict:
    """
    Detect emotions for a given text using pretrained transformer classification.

    Returns:
        {
            "emotions": {"anger": float, "disgust": float, "fear": float, "joy": float, "sadness": float, "surprise": float, "neutral": float},
            "dominant_emotion": str,
            "dominant_score": float,
            "model": str,
        }
    """
    default_scores = {
        "anger": 0.0,
        "disgust": 0.0,
        "fear": 0.0,
        "joy": 0.0,
        "sadness": 0.0,
        "surprise": 0.0,
        "neutral": 0.0,
    }
    if not text or not text.strip():
        return {
            "emotions": default_scores,
            "dominant_emotion": "neutral",
            "dominant_score": 0.0,
            "model": "none (empty input)",
        }

    clf, model_name = _load_emotion_model()
    raw_output = clf(text[:1500], truncation=True)

    # top_k=None returns [[{"label": ..., "score": ...}, ...]]
    items: List[Dict] = raw_output[0] if raw_output and isinstance(raw_output[0], list) else raw_output
    scores = dict(default_scores)
    top_label = "neutral"
    top_score = 0.0

    for item in items:
        lbl = str(item.get("label", "")).lower()
        sc = round(float(item.get("score", 0.0)), 4)
        if lbl in scores:
            scores[lbl] = sc
        if sc > top_score:
            top_score = sc
            top_label = lbl

    return {
        "emotions": scores,
        "dominant_emotion": top_label,
        "dominant_score": top_score,
        "model": model_name,
    }
