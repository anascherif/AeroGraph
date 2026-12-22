# Third-party software and models

AeroGraph's own source code is under the [MIT License](LICENSE). It installs
and downloads the parts below, which keep their own licences. This page is a
summary, not legal advice.

## The one that matters most: Ultralytics YOLO is AGPL-3.0

The object detector (the `ultralytics` package and the YOLO11n weights, also
after export to ONNX) is under [AGPL-3.0](https://github.com/ultralytics/ultralytics/blob/main/LICENSE).
MIT code may be combined with it, but AeroGraph **running with YOLO** has to
follow the AGPL as a whole:

| What you do | What it asks of you |
|---|---|
| Run it at home for yourself | Nothing |
| Give someone a copy, or a Docker image built from this repository | Pass on the complete source, your changes included, under the AGPL's terms |
| Let other people use your modified version over a network | Offer those users its complete source |
| Put it in a closed-source product | Get an [Ultralytics Enterprise licence](https://www.ultralytics.com/license), or replace the detector |

The detector is used only through `backend/pipeline/detector.py` and
`backend/pipeline/export_model.py`, so it can be replaced. AeroGraph's own
files stay MIT and can be reused on their own under MIT.

## Models

Downloaded on first use; none is stored in this repository.

| Model | Used for | Licence |
|---|---|---|
| YOLO11n (Ultralytics) | Detecting objects | AGPL-3.0 |
| YOLOE-11S (Ultralytics), only after `scripts/get_wide_detector.py` | About 60 more kinds of things | AGPL-3.0 |
| CLIP RN50 (OpenAI) | Scene search, rooms, taught things | MIT |
| DINOv3 ViT-S/16 (Meta) | Telling objects apart | [DINOv3 License](https://ai.meta.com/resources/models-and-libraries/dinov3-license/), accepted by each user |
| DINOv2-small (Meta) | The same, when DINOv3 is not available | Apache-2.0 |
| Depth Anything V2 Small, indoor metric | Distance from one camera | Apache-2.0 (the Small models only; Base and Large are non-commercial) |
| MediaPipe palm detection (Google), ONNX copy by OpenCV | Leading the hand | Apache-2.0 |
| PP-OCRv6 small (PaddlePaddle), inside the `rapidocr` package | Reading print | Apache-2.0 |
| Parakeet TDT 0.6B v3 (NVIDIA) | Offline speech-to-text | CC-BY-4.0 |

`scripts/wide_vocabulary.npz` holds the names YOLOE looks for as numbers. They
were computed with Apple's MobileCLIP text model, which has
[its own licence](https://github.com/apple/ml-mobileclip); the model itself is
not included.

## Main libraries

| Library | Licence |
|---|---|
| PyTorch | BSD-3-Clause |
| Transformers, ChromaDB, RapidOCR | Apache-2.0 |
| OpenCLIP, onnx-asr, faster-whisper, FastAPI, Next.js | MIT |
| python-telegram-bot | LGPL-3.0 |
| pyttsx3 | MPL-2.0 |

The object memory follows the method of
[REMIND](https://github.com/cvar-vision-dl/remind-reid-tracker) (MIT), and the
choice of speech model that of [Handy](https://github.com/cjpais/handy) (MIT).
