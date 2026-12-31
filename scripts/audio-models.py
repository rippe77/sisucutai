"""Install only the optional audio model files."""
from sisucutai.core import Config
from sisucutai.install import audio_install


if __name__ == "__main__":
    audio_install(Config())
