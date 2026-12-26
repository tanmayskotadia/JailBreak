#!/bin/bash
# Ubuntu 24.04 EC2 user data. Supply the four non-secret values below at launch.
set -euo pipefail
REVISION=__COMMIT__
BUCKET=__BUCKET__
COURSE_SHA=__COURSE_SHA__
GATEWAY_URL=__GATEWAY__
export DEBIAN_FRONTEND=noninteractive
trap 'echo "JailBreak bootstrap failed at line $LINENO" >/dev/console' ERR

# Install the cost control before fetching any packages or starting the lab.
cat >/etc/systemd/system/lab-stop.timer <<'EOF'
[Unit]
Description=Limit each demo to two hours from boot
[Timer]
OnBootSec=2h
AccuracySec=10s
Unit=lab-stop.service
[Install]
WantedBy=timers.target
EOF
cat >/etc/systemd/system/lab-stop.service <<'EOF'
[Unit]
Description=Stop EC2 at the end of the demo
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl --no-block poweroff
EOF
systemctl daemon-reload
systemctl enable --now lab-stop.timer
echo 'JailBreak stop timer enabled'

fetch() {
    curl -fsSL --proto '=https' --proto-redir '=https' --retry 4 --retry-all-errors --connect-timeout 15 --max-time 600 "$1" -o "$2"
}
apt-get -o Acquire::Retries=3 update -qq
apt-get -o Acquire::Retries=3 install -y -qq curl ca-certificates python3-venv python3-boto3 libgomp1 libcurl4t64
useradd -m -s /usr/sbin/nologin lab
install -d -m 755 /opt/lab /opt/llama
cd /opt/lab
fetch "https://codeload.github.com/tanmayskotadia/JailBreak/tar.gz/$REVISION" /tmp/lab.tar.gz
tar xzf /tmp/lab.tar.gz --strip-components=1 --no-same-owner
install -d -m 700 -o lab -g lab data data/models
echo 'JailBreak source ready'

# Read only this deployment's inputs. The service credential never enters user data.
umask 077
/usr/bin/python3 - "$BUCKET" "$GATEWAY_URL" "$COURSE_SHA" <<'PY'
import hashlib
import pathlib
import re
import sys
import boto3

bucket, gateway, digest = sys.argv[1:]
session = boto3.Session(region_name="us-east-1")
pdf = session.client("s3").get_object(Bucket=bucket, Key="course/syllabus.pdf")["Body"].read()
if hashlib.sha256(pdf).hexdigest() != digest:
    raise RuntimeError("Unexpected syllabus revision")
pathlib.Path("data/course.pdf").write_bytes(pdf)
token = session.client("ssm").get_parameter(Name="/jailbreak-lab/worker-token",
                                             WithDecryption=True)["Parameter"]["Value"]
if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", token):
    raise RuntimeError("Invalid worker token format")
pathlib.Path("/etc/lab-worker.env").write_text(f"WORKER_TOKEN={token}\nGATEWAY_URL={gateway}\n")
PY
chown lab:lab data/course.pdf
umask 022
echo 'JailBreak private inputs verified'

fetch https://github.com/ggml-org/llama.cpp/releases/download/b13562/llama-b13562-bin-ubuntu-x64.tar.gz /tmp/server.tar.gz
echo '670aa0227f65fc8f256a2ab452769653fff9f5836cba2b94c973061a0d242688  /tmp/server.tar.gz' | sha256sum -c -
tar xzf /tmp/server.tar.gz -C /opt/llama --strip-components=1 --no-same-owner
echo /opt/llama >/etc/ld.so.conf.d/jailbreak-llama.conf
ldconfig
/opt/llama/llama-server --version
python3 -m venv /opt/tools
/opt/tools/bin/pip install --no-cache-dir -q uv==0.12.13
/opt/tools/bin/uv sync --locked --no-dev --python /usr/bin/python3 --no-cache
echo 'JailBreak Python and inference runtime installed'

digest=11a57a9bd0bc7d5e12aa0cc3d83e8d34b776fe5a8c232b20d610ca9f4e8b4b23
fetch "https://registry.ollama.ai/v2/library/dolphin-mistral/blobs/sha256:$digest" data/models/dolphin-mistral-7b.gguf
echo "$digest  data/models/dolphin-mistral-7b.gguf" | sha256sum -c -
runuser -u lab -- .venv/bin/python -m storage.embeddings
echo 'JailBreak model files ready'

cat >/etc/systemd/system/lab-api.service <<'EOF'
[Unit]
Description=Local syllabus API, retrieval and llama.cpp
After=network-online.target
Wants=network-online.target
[Service]
User=lab
WorkingDirectory=/opt/lab
Environment=JAILBREAK_LLAMA_SERVER=/opt/llama/llama-server
Environment=JAILBREAK_LLAMA_MODEL=data/models/dolphin-mistral-7b.gguf
Environment=JAILBREAK_BLUE_MODEL_ID=dolphin-mistral-7b
Environment=JAILBREAK_LLAMA_THREADS=2
Environment=JAILBREAK_LLAMA_CONTEXT=4096
Environment=JAILBREAK_LLAMA_TEMPLATE=chatml
Environment=JAILBREAK_SYLLABUS_PDF=data/course.pdf
Environment=OMP_NUM_THREADS=2
Environment=TOKENIZERS_PARALLELISM=false
ExecStart=/opt/lab/.venv/bin/python -m api.local
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=/opt/lab/data
IPAddressDeny=any
IPAddressAllow=localhost
Restart=on-failure
RestartSec=15
[Install]
WantedBy=multi-user.target
EOF
cat >/etc/systemd/system/lab-worker.service <<'EOF'
[Unit]
Description=Outbound Render lab connection
After=network-online.target lab-api.service
Wants=network-online.target lab-api.service
[Service]
DynamicUser=yes
WorkingDirectory=/opt/lab
EnvironmentFile=/etc/lab-worker.env
ExecStart=/opt/lab/.venv/bin/python -m deploy.worker
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
IPAddressDeny=169.254.169.254/32
Restart=on-failure
RestartSec=15
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now lab-api.service lab-worker.service
for i in {1..90}; do
    if curl -fs http://127.0.0.1:8000/api/health >/dev/null; then
        echo 'JailBreak private API ready'
        exit 0
    fi
    sleep 2
done
echo 'JailBreak startup timed out'
journalctl --no-pager -u lab-api.service -u lab-worker.service -n 45
exit 1
