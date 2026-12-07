#!/bin/sh
# Start-up check of a built orca-config-cloud image, run the way a Kubernetes pod runs it:
#
#   contrib/docker-smoke.sh <image>
#
# Read-only root, /tmp as a tmpfs, all capabilities dropped, no privilege escalation, a
# volume at /data, the users file and the token key mounted read-only. It must:
#   - run as uid 10001 and answer /api/v1/health;
#   - log in the way Orca does (PKCE) and push a profile, which writes profiles/ and
#     presets/ in the store, the presets/ file resolved against the baked-in profiles;
#   - push that commit to a mirror (a bare repo on the volume, standing in for the NAS);
#   - have git and ssh that run as uid 10001 (ssh needs a passwd entry);
#   - stop cleanly on SIGTERM (docker stop), well inside the grace period.
# Everything is asked from inside the container with its own python3, so no port is
# published. Prints SMOKE-OK last on success.
set -eu
IMG=${1:?usage: $0 <image>}
NAME=occ-smoke-$$
VOL=occ-smoke-$$
CONF=$(mktemp -d)
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true; rm -rf "$CONF"; }
trap cleanup EXIT
fail() { echo "::error::smoke: $*"; docker logs "$NAME" 2>&1 | tail -40; exit 1; }
py() { docker exec "$NAME" python3 -c "$1"; }

HASH=$(printf 'smoke-password\n' | docker run --rm -i --read-only "$IMG" hash-password --stdin)
printf '{"users": [{"username": "smoke", "password_hash": "%s", "display_name": "Smoke"}]}\n' "$HASH" > "$CONF/users.json"
python3 -c 'import secrets; print(secrets.token_hex(32))' > "$CONF/jwt-secret"
chmod 0644 "$CONF/users.json" "$CONF/jwt-secret"

docker volume create "$VOL" >/dev/null
# The mirror: an empty bare repo on the volume, made by the image's own git as uid 10001.
docker run --rm -v "$VOL:/data" --entrypoint git "$IMG" init -q --bare -b main /data/mirror.git

docker run -d --name "$NAME" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  -v "$VOL:/data" -v "$CONF/users.json:/etc/orca-config-cloud/users.json:ro" \
  -v "$CONF/jwt-secret:/etc/orca-config-cloud/jwt-secret:ro" \
  -e ORCA_CLOUD_JWT_SECRET_FILE=/etc/orca-config-cloud/jwt-secret \
  -e ORCA_CLOUD_MIRROR=/data/mirror.git "$IMG" >/dev/null

i=0
until py "import urllib.request, json; assert json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=2))['status'] == 'ok'" 2>/dev/null; do
  [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" = true ] || fail "the container exited"
  i=$((i + 1)); [ $i -lt 30 ] || fail "no /api/v1/health answer in 30 s"; sleep 1
done
echo "health: ok"

uid=$(docker exec "$NAME" id -u)
[ "$uid" = 10001 ] || fail "runs as uid $uid, want 10001"
echo "uid: $uid"
docker exec "$NAME" ssh -V 2>&1 | grep -q OpenSSH || fail "no ssh client"
docker exec "$NAME" sh -c 'ssh -G -o BatchMode=yes example.invalid >/dev/null 2>&1' || fail "ssh can't run as uid 10001"
echo "ssh: ok"

py "
import base64, hashlib, json, secrets, urllib.request, uuid
B = 'http://127.0.0.1:8080'
def call(method, path, body=None, headers=None):
    req = urllib.request.Request(B + path, method=method, headers={'Content-Type': 'application/json', **(headers or {})},
                                 data=json.dumps(body).encode() if body is not None else None)
    return json.load(urllib.request.urlopen(req, timeout=10))
verifier = secrets.token_urlsafe(48)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
code = call('POST', '/auth/v1/authorize', {'username': 'smoke', 'password': 'smoke-password',
            'code_challenge': challenge, 'code_challenge_method': 'S256'})['code']
tok = call('POST', '/auth/v1/token?grant_type=pkce', {'auth_code': code, 'code_verifier': verifier})['access_token']
content = {'name': 'Smoke PLA', 'type': 'filament', 'inherits': 'Generic PLA @System', 'version': '2.5.0.3',
           'nozzle_temperature': '215,215', 'filament_settings_id': '\"Smoke PLA\"'}
r = call('POST', '/api/v1/sync/push', {'id': str(uuid.uuid4()), 'name': 'Smoke PLA', 'content': content},
         {'Authorization': 'Bearer ' + tok})
assert r['updated_time'] > 0, r
print('login + push: ok')
"

docker exec "$NAME" git --git-dir /data/store.git show 'main:presets/filament/Smoke PLA.json' > "$CONF/preset.json" \
  || fail "no presets/ file in the store"
python3 - "$CONF/preset.json" <<'PY' || fail "the presets/ file is not Orca's form"
import json, sys
raw = open(sys.argv[1], "rb").read()
d = json.loads(raw)
assert raw.startswith(b'{\n\t'), raw[:20]
assert d["nozzle_temperature"] == ["215", "215"] and d["from"] == "User", d
assert d["filament_extruder_variant"], d  # from the baked-in parent: the profiles resolved
PY
echo "presets/: ok"

i=0
until [ "$(docker exec "$NAME" git --git-dir /data/mirror.git rev-parse -q --verify main 2>/dev/null)" = \
        "$(docker exec "$NAME" git --git-dir /data/store.git rev-parse main)" ]; do
  i=$((i + 1)); [ $i -lt 20 ] || fail "the mirror did not get the commit"; sleep 0.5
done
echo "mirror: ok"

start=$(date +%s)
docker stop -t 20 "$NAME" >/dev/null
took=$(( $(date +%s) - start ))
code=$(docker inspect -f '{{.State.ExitCode}}' "$NAME")
[ "$code" = 0 ] && [ "$took" -lt 10 ] || fail "docker stop: exit $code after ${took}s (want 0, quickly)"
echo "stop: exit 0 in ${took}s"
echo SMOKE-OK
