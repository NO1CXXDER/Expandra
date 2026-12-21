# Expandra

[English](#english)

Expandra는 GitHub, Hugging Face, arXiv, Hacker News에서 새 AI 기술을 찾고, 내 관심사와 PC 환경에 맞는 후보를 추천하는 오픈소스 CLI입니다. 터미널에서 인기 지표의 변화, 실행 조건, 원문에 나온 설치 방법을 확인할 수 있습니다. 기본 기능에는 LLM이나 유료 구독이 필요하지 않습니다.

## 설치와 첫 실행

Python 3.11 이상, Git, [uv](https://docs.astral.sh/uv/)가 필요합니다. 비공개 저장소에서 설치하려면 GitHub 접근 권한과 Git 인증이 필요합니다.

```sh
uv tool install git+https://github.com/NO1CXXDER/Expandra.git
```

터미널에서 `expandra`를 입력하면 메뉴가 열립니다. ↑·↓로 이동하고 Enter로 선택하세요. 처음에는 **사용자 설정**이 선택됩니다. 설정을 마친 뒤 **지금 수집하기**를 직접 선택하면 수집이 시작됩니다. 메뉴에서 Q를 누르면 종료합니다.

각 명령을 직접 실행할 수도 있습니다. `expandra --help`와 입력 또는 출력이 파이프에 연결된 `expandra`는 도움말을 표시합니다.

```sh
expandra init
```

**사용자 설정**과 옵션 없는 `expandra init`은 터미널에서 같은 화면을 엽니다.

1. ↑·↓로 이동하고 Enter로 화면 언어를 고르세요. 관심 분야와 관심 언어는 **Space**로 여러 개를 선택하거나 해제하고 Enter로 넘어갑니다. 먼저 고른 분야부터 검색합니다. 예를 들어 **음성 인식**과 **한국어**를 고르고, 추가 검색어는 건너뛸 수 있습니다.
2. 운영체제, 메모리, 가속 장치와 외부 API가 필요한 기술의 추천 여부를 확인하세요. 항목을 선택하면 수정할 수 있습니다. 탐색 주기는 목록에서 고르거나 `45m`, `3h`처럼 입력하세요.
3. 로컬 요약은 나중에 설정할 수 있습니다. 마지막 화면에서 항목을 선택하면 그 부분만 다시 수정합니다. **설정 저장**으로 확정하고 **지금 수집하기**로 첫 수집을 시작하세요. 선택 화면에서 Q를 누르거나 저장 전에 Ctrl+C를 누르면 변경 사항을 버립니다.

기존 `init` 옵션을 지정하거나 입출력을 리디렉션하면 기존 줄 단위 입력을 사용합니다. 자동화에는 `expandra init --yes --field speech-recognition --language ko --interval 2h`처럼 필수 주기를 포함하세요.

**등록한 키워드는 GitHub에 전송될 수 있습니다.** 첫 수집 전에 [데이터 처리](#데이터-처리)를 확인하세요.

```sh
expandra sync
expandra trends --limit 5
```

- `sync`는 네 출처의 공개 자료를 한 번 수집합니다.
- `trends`는 추천 순위와 이유를 보여 줍니다. 첫 수집에서는 비교 시점이 없어 **관측 중**으로 표시하고 현재 인기도를 사용합니다. 이후 관측값이 쌓이면 24시간 전과 비교합니다.
- `expandra show 7`에서 `7`을 목록에 나온 기술 ID로 바꾸세요. 실행 조건과 근거, 라이선스, 설치 안내, 원문 링크를 확인할 수 있습니다. **설치 명령은 실행 전에 직접 검토하세요.** Expandra는 해당 명령을 실행하지 않습니다.
- `expandra watch`는 실행 중에만 저장된 주기로 수집하고 터미널에 알림을 표시합니다. `expandra watch --interval 30m`은 이번 실행에만 30분을 적용합니다. Ctrl+C로 종료합니다.
- `expandra --lang en trends`는 이번에만 영어로 표시합니다. 전체 옵션은 `expandra --help`와 `expandra init --help`에서 확인하세요.

## 데이터 처리

프로필, 수집 자료, 지표 이력, 알림과 요약 캐시는 기본적으로 내 PC의 `~/.expandra/expandra.db`에 저장됩니다. `EXPANDRA_DB`로 경로를 변경할 수 있습니다. DB와 부속 파일을 공개 저장소에 올리지 마세요.

| 출처 | 수집할 때 보내는 검색 정보 |
|---|---|
| GitHub | 분야별 토픽과 키워드, 직접 등록한 영문 키워드 |
| Hugging Face | 최신·인기 모델 정렬 조건과 분야별 작업 태그 |
| arXiv | 고정된 논문 분류 `cs.AI`, `cs.CL`, `cs.LG`, `cs.CV` |
| Hacker News | 게시물 목록과 ID를 요청하고 키워드는 PC에서 대조 |

**키워드에 비밀번호, 토큰, 고객명이나 내부 프로젝트명을 넣지 마세요.** OS, 메모리, 가속기, 관심 언어와 조회 이력은 검색 요청에 포함하지 않습니다. `--no-allow-remote-api`는 추천할 기술의 실행 조건을 지정합니다. 이 옵션을 설정해도 `sync`와 `watch`는 외부 출처에 접속합니다.

GitHub 인증은 선택 사항입니다. 필요한 경우 `EXPANDRA_GITHUB_TOKEN` 환경 변수로만 전달하세요. Expandra는 `.env`를 읽지 않습니다.

## 선택 기능 · 로컬 요약

기본 위치는 `~/.expandra/runtime/llama-b13408/llama-server`(Windows에서는 `llama-server.exe`)와 `~/.expandra/models/Qwen3-4B-Q4_K_M.gguf`입니다. 두 파일이 있으면 등록할지 선택할 수 있습니다. 다른 위치라면 **파일 경로 직접 입력**을 고르세요. 초기 설정에서는 파일을 다운로드하거나 서버를 실행하지 않습니다.

[llama.cpp 공식 릴리스](https://github.com/ggml-org/llama.cpp/releases)의 `llama-server`와 [Qwen3 4B](https://huggingface.co/Qwen/Qwen3-4B-GGUF)의 `Qwen3-4B-Q4_K_M.gguf`를 직접 받은 뒤 `expandra init`에서 두 경로를 등록하세요. 모델 파일의 이름, 크기와 SHA-256을 [모델 목록](expandra/data/models.json)과 대조합니다.

`show`에서 새 요약이 필요할 때만 `127.0.0.1`에서 서버를 실행합니다. 모델이 없거나 검증에 실패하면 가능한 경우 원문을 발췌해 보여 줍니다. 자동 검사는 사실의 정확성을 보장하지 않으므로 인용된 원문을 확인하세요. 모델에는 Expandra의 [MIT 라이선스](LICENSE)와 별개로 해당 모델의 라이선스가 적용됩니다.

원문 대조에 실패한 요약은 같은 언어와 입력으로 다시 열어도 자동으로 생성되지 않습니다. `expandra --lang en show 7 --retry-summary`로 영어 요약을 한 번 다시 시도할 수 있습니다. `7`은 목록의 기술 ID로 바꾸세요. 검증을 통과한 요약은 그대로 사용합니다.

## 개발

저장소를 복제한 후 [협업 문서](docs/COLLABORATION.md)를 참고하세요. 개발 기준은 Python 3.14입니다.

```sh
uv sync --locked
uv run expandra --help
uv run pytest
uv run ruff check
uv run ruff format --check
```

---

## English

Expandra is an open-source CLI for finding AI projects, models and papers on GitHub, Hugging Face, arXiv and Hacker News. It ranks candidates for your interests and computer, tracks changes in popularity and quotes setup instructions from the source. Core features work without an LLM or a paid subscription.

### Install and run

You need Python 3.11+, Git and [uv](https://docs.astral.sh/uv/). While the repository is private, installation requires repository access and authenticated Git.

```sh
uv tool install git+https://github.com/NO1CXXDER/Expandra.git
```

Run `expandra --lang en` to open the English menu. Use ↑ and ↓ to move, Enter to select and Q to quit. The first run highlights **Preferences**. Select **Collect now** when you are ready to start a scan.

You can also run commands directly. Use `expandra --help` for help. Running `expandra` without a command also prints help when input or output is redirected.

```sh
expandra --lang en init
```

**Preferences** and `expandra init` without command options open the same setup in a terminal.

1. Use ↑ and ↓ to move and Enter to choose your display language. Choose **English** to keep it for future sessions. Press **Space** to toggle multiple fields or languages, then Enter to continue. The order you select fields determines their search priority. Try **Speech recognition** and **English**. You can skip extra keywords.
2. Check the OS, memory, accelerator and whether to include technologies requiring a remote API. Select a row to change it. Choose a scan interval or enter a custom value such as `45m` or `3h`.
3. You can defer local summaries. On the review screen, select a row to edit it or **Save settings** to finish. Choose **Collect now** to start scanning. Press Q on a selection screen or Ctrl+C before saving to discard changes.

Passing options to `init` or redirecting input or output preserves the original line prompts. For automation, include the required interval, as in `expandra init --yes --field speech-recognition --language en --interval 2h`.

**Custom keywords can be sent to GitHub.** Review [Data and privacy](#data-and-privacy) before your first scan.

```sh
expandra sync
expandra trends --limit 5
```

- `sync` collects public data from the four sources once.
- `trends` shows the ranking and the reasons behind it. On the first scan it uses current popularity while it gathers observations. Later scans can show 24-hour changes.
- In `expandra show 7`, replace `7` with an ID from your results. Check the requirements, evidence, license, setup guide and original links. **Review commands before running them.** Expandra does not execute the quoted commands.
- `expandra watch` scans at the saved interval and displays alerts in the terminal while running. Use `expandra watch --interval 30m` to override the interval for one session. Press Ctrl+C to stop.
- `expandra --lang ko trends` switches to Korean for one run. See `expandra --help` and `expandra init --help` for options.

### Data and privacy

Your profile, collected content, metric history, alerts and cached summaries are stored in a local SQLite database at `~/.expandra/expandra.db` by default. Set `EXPANDRA_DB` to change the path. Keep the database and its sidecar files out of public repositories.

| Source | Search information sent during collection |
|---|---|
| GitHub | Topics and keywords for selected and default fields, including custom English keywords |
| Hugging Face | Sorting options for recent and popular models, plus task tags |
| arXiv | Fixed categories `cs.AI`, `cs.CL`, `cs.LG`, `cs.CV` |
| Hacker News | Story lists and IDs. Keyword matching runs locally. |

**Keep passwords, tokens, client names and internal project names out of keywords.** Search requests exclude your OS, RAM, accelerator, language preference and viewing history. The `--no-allow-remote-api` option sets a requirement for recommended technologies. Both `sync` and `watch` still contact external sources.

GitHub authentication is optional. Supply a token only through the `EXPANDRA_GITHUB_TOKEN` environment variable. Expandra does not load `.env` files.

### Optional local summaries

Setup checks for `~/.expandra/runtime/llama-b13408/llama-server` (`llama-server.exe` on Windows) and `~/.expandra/models/Qwen3-4B-Q4_K_M.gguf`. When it finds both, you can choose to register them. For other locations, choose **Enter file paths**. Setup does not download files or start the server.

Download `llama-server` from the [official llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases) and `Qwen3-4B-Q4_K_M.gguf` from [Qwen3 4B](https://huggingface.co/Qwen/Qwen3-4B-GGUF). Register both paths in `expandra init`. Expandra checks the model filename, size and SHA-256 against its [model catalog](expandra/data/models.json).

When a new summary is needed, `show` starts a local server on `127.0.0.1`. If the model is unavailable or validation fails, Expandra shows source excerpts when available. Check the cited text for factual accuracy. Each model has its own license separate from Expandra's [MIT license](LICENSE).

If a summary fails verification, opening the same input in the same language reuses the failure status. Run `expandra --lang en show 7 --retry-summary` to retry once in English. Replace `7` with the technology ID from your results. Valid cached summaries are reused.

### Development

Clone the repository and see the [collaboration guide](docs/COLLABORATION.md). Development uses Python 3.14.

```sh
uv sync --locked
uv run expandra --help
uv run pytest
uv run ruff check
uv run ruff format --check
```
