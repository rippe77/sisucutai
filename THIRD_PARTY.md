# Third-party components

SisuCutAI's [MIT licence](LICENSE) covers this project's code. External components retain their own terms. This inventory covers the principal dependencies. Check the notices in the exact distributions, including transitive dependencies and embedded libraries, when preparing a redistributable package.

The [Python lock](uv.lock), [graphics lock](tools/hyperframes/package-lock.json) and [tool and model pins](dependencies.toml) identify the versions selected for installation. The public checkout contains installation instructions and metadata. Downloads stay in the local environment and private workspace.

| Component | Purpose | Licence or distribution notes |
| --- | --- | --- |
| [Python](https://docs.python.org/3/license.html) and [uv](https://github.com/astral-sh/uv) | Interpreter and environment | Python Software Foundation terms and included notices. uv offers MIT or Apache-2.0. |
| [NumPy](https://github.com/numpy/numpy/blob/main/LICENSE.txt), [Pillow](https://github.com/python-pillow/Pillow/blob/main/LICENSE) | Numerical processing, frames and graphics | NumPy has BSD-style terms and additional notices. Pillow uses the MIT-CMU licence. |
| [OpenCV](https://github.com/opencv/opencv/blob/5.1.0/LICENSE) and [Python packaging scripts](https://github.com/opencv/opencv-python/blob/5.x/LICENSE.txt) | Local vision and tracking | Apache-2.0 for the current OpenCV library, MIT for the packaging scripts. Check the wheel's third-party notices. |
| [jsonschema](https://github.com/python-jsonschema/jsonschema/blob/main/COPYING), [packaging](https://github.com/pypa/packaging/blob/main/LICENSE), [pytest](https://github.com/pytest-dev/pytest/blob/main/LICENSE) | Validation, release comparisons and tests | MIT, Apache-2.0 or BSD-2-Clause for packaging, and MIT respectively. |
| [reframe360 fork](https://github.com/rippe77/reframe360/tree/local-render-speed) | Native 360° processing | MIT for the renderer source. Check the package for its separate toolchain and media notices. |
| [FFmpeg and FFprobe](https://www.ffmpeg.org/legal.html) | Media decoding, analysis, filtering and encoding | The applicable terms depend on build configuration, including LGPL or GPL components. Retain the matching source and licence information when distributing binaries. |
| [Node.js](https://github.com/nodejs/node/blob/main/LICENSE), [Puppeteer Core](https://github.com/puppeteer/puppeteer/blob/main/LICENSE) | Local browser control | Node.js includes MIT and other notices. Puppeteer uses Apache-2.0. The installed browser has its own terms. |
| [HyperFrames](https://github.com/heygen-com/hyperframes/blob/main/LICENSE), [Three.js](https://github.com/mrdoob/three.js/blob/dev/LICENSE) | Animation runtime and 3D rendering | Apache-2.0 and MIT respectively. |
| [esbuild](https://github.com/evanw/esbuild/blob/main/LICENSE.md) | Local browser bundle for Three.js | MIT. |
| [GSAP](https://gsap.com/standard-license/) | Timeline animation | GSAP Standard License. Review its restrictions on competing visual animation builders before changing the product or bundling the library. |
| [Faster Whisper](https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE), [Whisper Small conversion](https://huggingface.co/Systran/faster-whisper-small) | Speech transcription | MIT for the library and the referenced model card. |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime/blob/main/LICENSE), [YAMNet ONNX conversion](https://huggingface.co/mydubber-org/yamnet-onnx) | Sound events | MIT for the runtime, Apache-2.0 on the model card. |
| [InQik LUTs](https://inqik.com/tools/free-luts/) | Optional colour treatments | Obtain the publisher's ZIP separately. Keep the LUTs private unless you have permission to redistribute them. |

Codex, Claude Code, Ollama models, Chrome, Edge, GitHub CLI, GPU drivers, system fonts and DaVinci Resolve are separately supplied tools or services. Review their terms and the rights to footage, graphics, fonts and music for each delivery.
