# Expandra

IT 실무자를 위한 오픈소스 CLI 기반 개인 맞춤형 AI 기술 탐색 에이전트입니다. GitHub, Hugging Face, arXiv, Hacker News에서 새 AI 기술을 모으고, 내 관심 분야와 개발 환경에 맞는 후보를 고르고, 공식 문서에서 설치 안내를 인용해 보여 줍니다.

> 개발 중입니다. 아직 명령 대부분이 동작하지 않습니다.

[English](#english)

## 설치

Python 3.11 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```
uv tool install git+https://github.com/NO1CXXDER/Expandra.git
```

## 사용법

| 명령 | 하는 일 |
|---|---|
| `expandra init` | 관심 분야, OS, 메모리, 로컬 실행 조건, 화면 언어, 기본 탐색 주기를 등록합니다 |
| `expandra sync` | 네 출처에서 새 기술을 한 번 수집합니다 |
| `expandra trends --limit 5` | 관심사에 맞는 기술 순위를 보입니다 |
| `expandra show <기술 ID>` | 기술 하나의 호환성, 설치 안내, 요약을 보입니다 |
| `expandra watch` | 저장한 주기마다 새 기술을 찾습니다. `--interval 30m`은 이번 실행에만 적용됩니다 |

한 번만 다른 화면 언어로 보려면 `expandra --lang en <명령>`처럼 씁니다.

## 로컬 모델

요약 기능은 선택이며, 사용자가 직접 받은 [llama.cpp](https://github.com/ggml-org/llama.cpp)의 `llama-server`와 GGUF 모델 파일로만 동작합니다. 모델 라이선스는 Expandra의 라이선스(MIT)와 별개입니다. 각 모델의 라이선스를 따로 확인하세요.

## 개발

```
uv sync
uv run expandra --help
uv run pytest
uv run ruff check
```

개발 기준은 `PROJECT_PROPOSAL.md`(기획서)와 [`docs/COLLABORATION.md`](docs/COLLABORATION.md)(협업 규칙)입니다.

## 라이선스

[MIT](LICENSE)

---

## English

Expandra is an open-source, CLI-based AI technology scout for IT practitioners. It collects new AI projects from GitHub, Hugging Face, arXiv and Hacker News, ranks the ones that fit your interests and development environment, and quotes setup instructions from the official documents.

> Work in progress. Most commands are not implemented yet.

### Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```
uv tool install git+https://github.com/NO1CXXDER/Expandra.git
```

### Usage

| Command | What it does |
|---|---|
| `expandra init` | Registers your fields of interest, OS, memory, local runtime, display language and default scan interval |
| `expandra sync` | Collects new technologies from the four sources once |
| `expandra trends --limit 5` | Ranks technologies that match your interests |
| `expandra show <tech ID>` | Shows compatibility, setup instructions and a summary for one technology |
| `expandra watch` | Scans at the saved interval. `--interval 30m` applies to this run only |

Use `expandra --lang en <command>` to switch the display language for one run.

### Local model

Summaries are optional. They run only with a `llama-server` binary from [llama.cpp](https://github.com/ggml-org/llama.cpp) and a GGUF model file that you download yourself. Model licenses are separate from Expandra's MIT license; check each model's license.

### License

[MIT](LICENSE)
