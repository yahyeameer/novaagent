#!/usr/bin/env bash
# Put NOVA on any Linux server that has Docker: a VPS, a machine in an office, a cloud VM.
#
#   deploy/install.sh --tenant acme --name "Acme Ltd" \
#       --provider bedrock --model eu.anthropic.claude-sonnet-5-5 --region eu-west-2
#
#   deploy/install.sh --tenant acme --provider anthropic --model claude-sonnet-5-5 \
#       --key ANTHROPIC_API_KEY          # asks for the key, or reads it from the environment
#
# Run it again to update: it builds the current checkout, replaces the container, and puts the
# old one back if the new one does not become healthy. Agents, schedules, history and keys are
# in a Docker volume and are kept. Leave the model options out when updating.
#
# One client per run. For a second client on the same server use another --tenant and --port;
# it gets its own container, volume and keys. Two clients never share one.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
say() { printf '%s\n' "$*"; }
die() { printf 'install: %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '2,17s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"
    cat <<'HELP'

Options:
  --tenant ID          short id for this client: lowercase letters, digits, hyphens (required)
  --name NAME          the company's name
  --provider NAME      bedrock, anthropic, openrouter, openai, ... or a name for your own server
  --model ID           the provider's id for the model
  --region REGION      AWS region (bedrock)
  --endpoint URL       your own OpenAI-compatible server
  --key VARIABLE       name of a variable holding a key; may be repeated
  --port PORT          dashboard port on this server, reachable only from it (default 8787)
  --image IMAGE        use this image instead of building one from this checkout
  --wait SECONDS       how long to wait for a healthy start (default 180)
HELP
}

tenant="" name="" provider="" model="" region="" endpoint="" port="" image="" wait_seconds=180
keys=()
while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --tenant|--name|--provider|--model|--region|--endpoint|--key|--port|--image|--wait)
            [ $# -ge 2 ] || die "$1 needs a value"
            case "$1" in
                --tenant) tenant="$2" ;; --name) name="$2" ;; --provider) provider="$2" ;;
                --model) model="$2" ;; --region) region="$2" ;; --endpoint) endpoint="$2" ;;
                --key) keys+=("$2") ;; --port) port="$2" ;; --image) image="$2" ;;
                --wait) wait_seconds="$2" ;;
            esac
            shift 2 ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
done

[[ "$tenant" =~ ^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$ ]] || die "--tenant is required: lowercase letters, digits and hyphens"
[ -z "$port" ] || [[ "$port" =~ ^[0-9]+$ ]] || die "--port must be a number"
[[ "$wait_seconds" =~ ^[0-9]+$ ]] || die "--wait must be a number of seconds"
[ -n "$provider" ] && [ -z "$model" ] && die "--provider needs --model"
[ -n "$model" ] && [ -z "$provider" ] && die "--model needs --provider"
[ "$provider" = bedrock ] && [ -z "$region" ] && die "bedrock needs --region, for example eu-west-2"

[ "$(uname -s)" = Linux ] || die "this installs on a Linux server. On a Mac or Windows machine, run it inside a Linux VM"
command -v docker >/dev/null || die "Docker is not installed. Install it with: curl -fsSL https://get.docker.com | sudo sh"
docker info >/dev/null 2>&1 || die "cannot use Docker as $(id -un). Start it (sudo systemctl start docker) or run this with sudo"

container="nova-$tenant"
volume="nova-$tenant"
previous="$container-previous"

# --- settings: kept on the server between runs, readable only by whoever installs ------------
config_dir="${NOVA_CONFIG_DIR:-$([ "$(id -u)" = 0 ] && echo /etc/nova || echo "$HOME/.config/nova")}"
settings="$config_dir/$tenant.env"
(umask 077; mkdir -p "$config_dir"; touch "$settings")
chmod 600 "$settings"

put() { # put NAME VALUE: replace one line. Docker reads the file literally, so no quoting.
    case "$2" in *$'\n'*) die "$1 must be a single line" ;; esac
    local rest; rest="$(grep -v "^$1=" "$settings" || true)"
    (umask 077; { [ -z "$rest" ] || printf '%s\n' "$rest"; printf '%s=%s\n' "$1" "$2"; } > "$settings.new")
    mv "$settings.new" "$settings"
}
get() { sed -n "s/^$1=//p" "$settings" | tail -1; }

put NOVA_TENANT_ID "$tenant"
[ -z "$name" ] || put NOVA_TENANT_NAME "$name"
[ -z "$provider" ] || { put NOVA_PROVIDER "$provider"; put NOVA_MODEL "$model"; }
[ -z "$region" ] || { put NOVA_REGION "$region"; put AWS_REGION "$region"; }
[ -z "$endpoint" ] || put NOVA_ENDPOINT "$endpoint"
port="${port:-$(get NOVA_BIND_PORT)}"; port="${port:-8787}"
put NOVA_BIND_PORT "$port"
for key in "${keys[@]+"${keys[@]}"}"; do
    [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || die "--key takes the NAME of a variable, such as ANTHROPIC_API_KEY, never the key itself"
    value="${!key:-}"
    if [ -z "$value" ] && [ -t 0 ]; then read -r -s -p "$key: " value; echo; fi
    [ -n "$value" ] || die "$key is empty. Set it in the environment or run this in a terminal"
    put "$key" "$value"
    # Your own server reads its key from the variable you name; the known providers have theirs.
    [ -z "$endpoint" ] || put NOVA_API_KEY_ENV "$key"
done

if ! docker container inspect "$container" >/dev/null 2>&1 && (: <"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    die "port $port is already in use on this server. Choose another with --port"
fi

# --- image -----------------------------------------------------------------------------------
if [ -z "$image" ]; then
    say "Building NOVA from this checkout. The first time takes a few minutes."
    IMAGE_NAME=nova-runtime "$repo_root/deploy/docker/build.sh"
    image="$(IMAGE_NAME=nova-runtime "$repo_root/deploy/docker/build.sh" --print-tag)"
elif ! docker image inspect "$image" >/dev/null 2>&1; then
    docker pull "$image"
fi

# --- replace the container --------------------------------------------------------------------
exists() { docker container inspect "$1" >/dev/null 2>&1; }

# A run that was interrupted between the two containers: the old one is the good one.
if exists "$previous"; then
    ! exists "$container" || docker rm -f "$container" >/dev/null
    docker rename "$previous" "$container"
fi

start_new() {
    # Host networking, with the dashboard on 127.0.0.1: it trusts callers on this machine, and
    # Docker's own network would make every browser look like a stranger. Nothing is published.
    docker run --detach --name "$container" --restart unless-stopped \
        --network host --env-file "$settings" --volume "$volume:/var/lib/nova" \
        --stop-timeout 40 --cap-drop ALL --security-opt no-new-privileges \
        --log-opt max-size=20m --log-opt max-file=5 \
        "$image" >/dev/null
}

healthy() {
    local deadline=$((SECONDS + wait_seconds))
    while [ "$SECONDS" -lt "$deadline" ]; do
        # Its own state first: with a port conflict something else would answer the check.
        [ "$(docker inspect --format '{{.State.Running}} {{.RestartCount}}' "$container")" = "true 0" ] || return 1
        if docker exec "$container" nova-healthcheck >/dev/null 2>&1; then
            sleep 3
            [ "$(docker inspect --format '{{.State.Running}} {{.RestartCount}}' "$container")" = "true 0" ] && return 0
            return 1
        fi
        sleep 2
    done
    return 1
}

if exists "$container"; then
    say "Updating $container"
    docker stop --time 40 "$container" >/dev/null
    docker rename "$container" "$previous"
fi
if start_new && healthy; then
    ! exists "$previous" || docker rm "$previous" >/dev/null
else
    say "NOVA did not become healthy. Its last output:" >&2
    docker logs --tail 30 "$container" >&2 2>&1 || true
    ! exists "$container" || docker rm -f "$container" >/dev/null
    if exists "$previous"; then
        docker rename "$previous" "$container"
        docker start "$container" >/dev/null
        die "the previous version is running again; nothing was lost"
    fi
    die "nothing was left running. Fix the problem above and run this again"
fi

say ""
docker exec "$container" nova doctor /var/lib/nova/bundle || true
cat <<DONE

NOVA is running for $tenant.

  Dashboard   on your own computer:  ssh -N -L $port:127.0.0.1:$port $(id -un)@<this server>
              then open              http://localhost:$port
  Logs        docker logs -f $container
  Update      git pull && deploy/install.sh --tenant $tenant
  Settings    $settings (keys are in here; keep it private)
  Data        Docker volume $volume

Anyone who can log in to this server can open the dashboard as an administrator.
DONE
