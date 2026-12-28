FROM python:3.11.18-slim-trixie

ENV PYTHONUTF8=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIDEO_AGENT_DATA=/var/lib/nivo \
    VIDEO_AGENT_OUTPUT=/exports

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-wqy-zenhei fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin nivo \
    && install -d -o nivo -g nivo /var/lib/nivo /exports

# uv.lock 只收录 Windows 安装包。用其中的版本约束共享依赖，由 pip 选择 Linux 轮子。
COPY pyproject.toml uv.lock ./
RUN python - <<'PY'
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

deps = tomllib.loads(Path("pyproject.toml").read_text())["project"]["dependencies"]
packages = tomllib.loads(Path("uv.lock").read_text())["package"]
pins = [f"{p['name']}=={p['version']}" for p in packages if "registry" in p["source"]]
with TemporaryDirectory() as work:
    constraints = Path(work) / "constraints.txt"
    constraints.write_text("\n".join(pins))
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-cache-dir",
                    "--only-binary=:all:", "-c", constraints, *deps], check=True)
PY
RUN python -m pip check

COPY . .
USER nivo
EXPOSE 8561
HEALTHCHECK --interval=20s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8561/_stcore/health', timeout=3).close()"]
CMD ["python", "-m", "streamlit", "run", "studio.py", "--server.address=0.0.0.0", "--server.port=8561", "--server.headless=true", "--server.fileWatcherType=none", "--client.toolbarMode=minimal"]
