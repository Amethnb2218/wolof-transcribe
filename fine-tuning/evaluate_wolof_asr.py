#!/usr/bin/env python
"""Reproducible FLEURS evaluation for the Wolof Whisper model family."""

from __future__ import annotations

import argparse
import gc
import importlib.metadata
import importlib.util
import json
import re
import time
import traceback
import unicodedata
from pathlib import Path

import jiwer
import numpy as np
import pandas as pd
import torch
from datasets import load_dataset
from huggingface_hub import snapshot_download


MODEL_REVISIONS = {
    "v1": ("momosl/whisper-wolof-v1", "2d8ede2488f52d70349f9d380daa949f26b8529a"),
    "v1-ct2": ("momosl/whisper-wolof-v1-ct2", "3ea1ba1679acd59fd686d64501ff0c58ffbd83d4"),
    "v2-ct2": ("momosl/whisper-wolof-v2-ct2", "0a89780cb46ef0c342322c03598f35feb888cb8e"),
    "final": ("momosl/whisper-wolof-final", "6a42b2781ae0a5dfc188e162c0ea4c5b8540739f"),
}
BASE_MODEL = "openai/whisper-large-v3"
BASE_MODEL_REVISION = "06f233fe06e710322aca913c1bc4249a0d71fce1"
DATASET = "google/fleurs"
DATASET_CONFIG = "wo_sn"
DATASET_REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
V1_REVISION = MODEL_REVISIONS["v1"][1]


def normalize(text: str, remove_punctuation: bool) -> str:
    text = unicodedata.normalize("NFC", text).casefold()
    if remove_punctuation:
        text = "".join(
            character
            for character in text
            if not unicodedata.category(character).startswith("P")
        )
    return re.sub(r"\s+", " ", text).strip()


def punctuation_sequence(text: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFC", text)
        if unicodedata.category(character).startswith("P")
    )


def score_text(reference: str, prediction: str) -> dict[str, float]:
    reference_words = normalize(reference, remove_punctuation=True)
    prediction_words = normalize(prediction, remove_punctuation=True)
    reference_raw = normalize(reference, remove_punctuation=False)
    prediction_raw = normalize(prediction, remove_punctuation=False)
    ref_punctuation = punctuation_sequence(reference)
    pred_punctuation = punctuation_sequence(prediction)

    return {
        "wer": 100.0 * jiwer.wer(reference_words, prediction_words),
        "cer": 100.0 * jiwer.cer(reference_words, prediction_words),
        "wer_with_punctuation": 100.0 * jiwer.wer(reference_raw, prediction_raw),
        "cer_with_punctuation": 100.0 * jiwer.cer(reference_raw, prediction_raw),
        "punctuation_sequence_cer": (
            100.0 * jiwer.cer(ref_punctuation, pred_punctuation)
            if ref_punctuation
            else (0.0 if not pred_punctuation else 100.0)
        ),
    }


def load_transformers_model(model_key: str, candidate_dir: str | None):
    from peft import PeftModel
    from transformers import (
        WhisperFeatureExtractor,
        WhisperForConditionalGeneration,
        WhisperProcessor,
        WhisperTokenizer,
    )

    if model_key == "v1":
        repo_id, revision = MODEL_REVISIONS[model_key]
        processor = WhisperProcessor.from_pretrained(repo_id, revision=revision)
        model = WhisperForConditionalGeneration.from_pretrained(
            repo_id,
            revision=revision,
            torch_dtype=torch.float16,
            device_map="auto",
        )
        return model.eval(), processor, revision

    if model_key == "final":
        repo_id, revision = MODEL_REVISIONS[model_key]
        feature_extractor = WhisperFeatureExtractor.from_pretrained(
            repo_id, revision=revision
        )
        tokenizer = WhisperTokenizer.from_pretrained(
            BASE_MODEL, revision=BASE_MODEL_REVISION
        )
        processor = WhisperProcessor(
            feature_extractor=feature_extractor,
            tokenizer=tokenizer,
        )
        base = WhisperForConditionalGeneration.from_pretrained(
            BASE_MODEL,
            revision=BASE_MODEL_REVISION,
            torch_dtype=torch.float16,
            device_map="auto",
        )
        model = PeftModel.from_pretrained(base, repo_id, revision=revision).eval()
        return model, processor, f"{revision};base={BASE_MODEL_REVISION}"

    if candidate_dir:
        candidate = Path(candidate_dir)
        adapter_config_path = candidate / "adapter_config.json"
        if adapter_config_path.exists():
            adapter_config = json.loads(adapter_config_path.read_text(encoding="utf-8"))
            base_id = adapter_config["base_model_name_or_path"]
            if base_id == MODEL_REVISIONS["v1"][0]:
                base_revision = V1_REVISION
            elif base_id == BASE_MODEL:
                base_revision = BASE_MODEL_REVISION
            else:
                raise ValueError(
                    f"Unpinned or unsupported adapter base: {base_id!r}"
                )
            processor = WhisperProcessor.from_pretrained(
                base_id, revision=base_revision
            )
            base = WhisperForConditionalGeneration.from_pretrained(
                base_id,
                revision=base_revision,
                torch_dtype=torch.float16,
                device_map="auto",
            )
            model = PeftModel.from_pretrained(base, str(candidate)).eval()
            return model, processor, f"local:{candidate.resolve()}"

    raise ValueError(f"{model_key} is not a Transformers model")


def predict_transformers(model, processor, audio: np.ndarray, language_mode: str) -> str:
    inputs = processor(
        audio,
        sampling_rate=16000,
        return_tensors="pt",
    )
    device = next(model.parameters()).device
    inputs = {key: value.to(device) for key, value in inputs.items()}
    kwargs = {
        "task": "transcribe",
        "max_new_tokens": 225,
        "num_beams": 5,
        "do_sample": False,
        "language": "fr" if language_mode == "fr" else None,
    }
    with torch.inference_mode():
        generated = model.generate(inputs["input_features"], **kwargs)
    return processor.batch_decode(generated, skip_special_tokens=True)[0].strip()


def predict_ct2(model, audio: np.ndarray, language_mode: str) -> tuple[str, int]:
    segments, _ = model.transcribe(
        audio,
        task="transcribe",
        language="fr" if language_mode == "fr" else None,
        beam_size=5,
        max_new_tokens=225,
        temperature=0.0,
        compression_ratio_threshold=None,
        log_prob_threshold=None,
        no_speech_threshold=None,
        condition_on_previous_text=False,
        vad_filter=False,
    )
    segment_list = list(segments)
    return " ".join(segment.text.strip() for segment in segment_list).strip(), len(segment_list)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("validation", "test"), default="validation")
    parser.add_argument(
        "--models",
        default="v1,v1-ct2,v2-ct2,final",
        help="Comma-separated model keys: v1,v1-ct2,v2-ct2,final",
    )
    parser.add_argument(
        "--language-modes",
        default="auto,fr",
        help="Use only auto or fr; Whisper's Wolof language token is not present.",
    )
    parser.add_argument("--candidate-dir", default=None)
    parser.add_argument("--max-samples", type=int, default=0)
    parser.add_argument("--output-dir", default="wolof-asr-evaluation")
    parser.add_argument(
        "--confirm-test-evaluation",
        action="store_true",
        help="Required for the final test split; use one mode selected on validation.",
    )
    args = parser.parse_args()

    model_keys = [key.strip() for key in args.models.split(",") if key.strip()]
    language_modes = [mode.strip() for mode in args.language_modes.split(",") if mode.strip()]
    if args.candidate_dir:
        model_keys.append("candidate")
    invalid = set(model_keys) - (set(MODEL_REVISIONS) | {"candidate"})
    if invalid:
        raise ValueError(f"Unknown model keys: {sorted(invalid)}")
    if not language_modes or set(language_modes) - {"auto", "fr"}:
        raise ValueError("language-modes accepts only 'auto' and/or 'fr'; never 'wo'.")
    if len(set(model_keys)) != len(model_keys):
        raise ValueError("Duplicate model keys are not allowed.")
    if len(set(language_modes)) != len(language_modes):
        raise ValueError("Duplicate language modes are not allowed.")
    if args.split == "test":
        if not args.confirm_test_evaluation:
            raise ValueError(
                "Test is sealed; pass --confirm-test-evaluation only after "
                "choosing one language mode on validation."
            )
        if len(language_modes) != 1 or args.max_samples:
            raise ValueError(
                "Final test requires exactly one validation-selected mode and "
                "the complete split."
            )

    dataset = load_dataset(
        DATASET,
        DATASET_CONFIG,
        split=args.split,
        revision=DATASET_REVISION,
    )
    if args.max_samples > 0:
        dataset = dataset.select(range(min(args.max_samples, len(dataset))))
    if not len(dataset):
        raise ValueError("The selected FLEURS split is empty.")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    summary: list[dict] = []
    failures: list[dict] = []

    def persist() -> None:
        pd.DataFrame(records).to_csv(output_dir / "predictions.csv", index=False)
        pd.DataFrame(summary).to_csv(output_dir / "summary.csv", index=False)
        pd.DataFrame(failures).to_csv(output_dir / "errors.csv", index=False)

    for model_key in model_keys:
        if model_key == "candidate":
            model_id, revision = args.candidate_dir, "local"
        else:
            model_id, revision = MODEL_REVISIONS[model_key]
        is_ct2 = model_key.endswith("-ct2")
        model = None
        processor = None
        try:
            if is_ct2:
                model_path = snapshot_download(repo_id=model_id, revision=revision)
                from faster_whisper import WhisperModel

                model = WhisperModel(
                    model_path,
                    device="cuda" if torch.cuda.is_available() else "cpu",
                    compute_type="float16" if torch.cuda.is_available() else "int8",
                )
                resolved_revision = revision
            else:
                local_candidate = (
                    args.candidate_dir if model_key == "candidate" else None
                )
                model, processor, resolved_revision = load_transformers_model(
                    model_key, local_candidate
                )

            for language_mode in language_modes:
                predictions = []
                references = []
                audio_seconds = 0.0
                elapsed_seconds = 0.0
                segment_counts = []
                if torch.cuda.is_available():
                    torch.cuda.reset_peak_memory_stats()

                for sample in dataset:
                    audio = sample["audio"]
                    if int(audio["sampling_rate"]) != 16000:
                        raise ValueError("FLEURS audio must be decoded at 16 kHz.")
                    waveform = np.asarray(audio["array"], dtype=np.float32)
                    duration = len(waveform) / 16000.0
                    started = time.perf_counter()
                    if is_ct2:
                        prediction, segment_count = predict_ct2(
                            model, waveform, language_mode
                        )
                    else:
                        prediction = predict_transformers(
                            model, processor, waveform, language_mode
                        )
                        segment_count = 1 if prediction else 0
                    elapsed = time.perf_counter() - started

                    reference = sample.get("raw_transcription")
                    reference_field = "raw_transcription"
                    if not reference:
                        reference = sample["transcription"]
                        reference_field = "transcription"
                    if not reference:
                        raise ValueError(
                            f"Empty reference for FLEURS id "
                            f"{sample.get('id', 'unknown')}."
                        )
                    scores = score_text(reference, prediction)
                    sample_id = sample.get("id", len(records))
                    gender = sample.get("gender", "")
                    records.append(
                        {
                            "model_key": model_key,
                            "model_id": model_id,
                            "model_revision": resolved_revision,
                            "dataset": DATASET,
                            "dataset_config": DATASET_CONFIG,
                            "dataset_revision": DATASET_REVISION,
                            "split": args.split,
                            "sample_id": sample_id,
                            "gender": gender,
                            "language_mode": language_mode,
                            "reference_field": reference_field,
                            "duration_seconds": duration,
                            "transcription_seconds": elapsed,
                            "segment_count": segment_count,
                            "reference": reference,
                            "prediction": prediction,
                            **scores,
                        }
                    )
                    predictions.append(prediction)
                    references.append(reference)
                    audio_seconds += duration
                    elapsed_seconds += elapsed
                    segment_counts.append(segment_count)

                gpu_peak_mb = None
                if torch.cuda.is_available() and not is_ct2:
                    gpu_peak_mb = torch.cuda.max_memory_allocated() / (1024**2)

                summary.append(
                    {
                        "status": "ok",
                        "model_key": model_key,
                        "model_id": model_id,
                        "model_revision": resolved_revision,
                        "dataset": DATASET,
                        "dataset_config": DATASET_CONFIG,
                        "dataset_revision": DATASET_REVISION,
                        "split": args.split,
                        "language_mode": language_mode,
                        "samples": len(references),
                        "is_full_split": args.max_samples == 0,
                        "wer_percent": 100.0
                        * jiwer.wer(
                            [normalize(x, True) for x in references],
                            [normalize(x, True) for x in predictions],
                        ),
                        "cer_percent": 100.0
                        * jiwer.cer(
                            [normalize(x, True) for x in references],
                            [normalize(x, True) for x in predictions],
                        ),
                        "wer_with_punctuation_percent": 100.0
                        * jiwer.wer(
                            [normalize(x, False) for x in references],
                            [normalize(x, False) for x in predictions],
                        ),
                        "cer_with_punctuation_percent": 100.0
                        * jiwer.cer(
                            [normalize(x, False) for x in references],
                            [normalize(x, False) for x in predictions],
                        ),
                        "punctuation_sequence_cer_percent": float(
                            np.mean(
                                [
                                    score_text(ref, hyp)[
                                        "punctuation_sequence_cer"
                                    ]
                                    for ref, hyp in zip(references, predictions)
                                ]
                            )
                        ),
                        "real_time_factor": (
                            elapsed_seconds / audio_seconds if audio_seconds else None
                        ),
                        "mean_segments_per_clip": (
                            float(np.mean(segment_counts)) if segment_counts else 0.0
                        ),
                        "torch_peak_gpu_mb": gpu_peak_mb,
                        "note": "CT2 peak VRAM is not measured by torch.cuda allocator.",
                    }
                )
                persist()
        except Exception as exc:
            failures.append(
                {
                    "model_key": model_key,
                    "model_id": model_id,
                    "revision": revision,
                    "stage": "load_or_inference",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
            traceback.print_exc()
        finally:
            if model is not None:
                del model
            if processor is not None:
                del processor
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            persist()

    run_manifest = {
        "dataset": DATASET,
        "dataset_config": DATASET_CONFIG,
        "dataset_revision": DATASET_REVISION,
        "split": args.split,
        "models": model_keys,
        "language_modes": language_modes,
        "max_samples": args.max_samples,
        "python": __import__("sys").version,
        "torch": torch.__version__,
        "cuda_available": torch.cuda.is_available(),
        "cuda_device": (
            torch.cuda.get_device_name(0) if torch.cuda.is_available() else None
        ),
        "package_versions": {
            package: importlib.metadata.version(package)
            for package in (
                "transformers",
                "faster-whisper",
                "ctranslate2",
                "datasets",
                "peft",
                "jiwer",
            )
            if importlib.util.find_spec(package.replace("-", "_"))
        },
        "final_adapter_base": (
            f"{BASE_MODEL}@{BASE_MODEL_REVISION}"
            if "final" in model_keys
            else None
        ),
    }
    (output_dir / "run_manifest.json").write_text(
        json.dumps(run_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    persist()
    print(f"Saved predictions and summary to {output_dir.resolve()}")


if __name__ == "__main__":
    main()
