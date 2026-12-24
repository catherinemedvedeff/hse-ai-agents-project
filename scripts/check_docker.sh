(
    set -euo pipefail
    export MSYS_NO_PATHCONV=1
    container_id=$(docker create --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m --cap-drop=ALL --security-opt no-new-privileges=true --memory=512m --cpus=1 --pids-limit=64 ai-agents-project python -m scripts.check_sandbox)
    trap 'docker rm "$container_id" >/dev/null' EXIT

    inspect() { docker inspect --format "$1" "$container_id"; }
    check() {
        local label="$1" format="$2" expected="$3" actual
        actual=$(inspect "$format")
        if [[ "$actual" != "$expected" ]]; then
            printf '%s: ожидалось %s, получено %s\n' "$label" "$expected" "$actual" >&2
            return 1
        fi
        printf '[PASS] %s: %s\n' "$label" "$actual"
    }

    check User '{{.Config.User}}' '10001:10001'
    check ReadOnly '{{.HostConfig.ReadonlyRootfs}}' 'true'
    tmp_options=$(inspect '{{index .HostConfig.Tmpfs "/tmp"}}')
    for option in rw noexec nosuid nodev size=64m; do
        [[ ",$tmp_options," == *",$option,"* ]] || { echo "Отсутствует параметр tmpfs: $option" >&2; exit 1; }
    done
    printf '[PASS] Tmpfs: %s\n' "$tmp_options"
    check CapDrop '{{json .HostConfig.CapDrop}}' '["ALL"]'
    check CapAdd '{{len .HostConfig.CapAdd}}' '0'
    security_options=$(inspect '{{range .HostConfig.SecurityOpt}}{{println .}}{{end}}')
    printf '%s\n' "$security_options" | grep -Eq '^no-new-privileges([=:]true)?$'
    printf '[PASS] NoNewPrivileges: %s\n' "$security_options"
    check Memory '{{.HostConfig.Memory}}' '536870912'
    check CPU '{{.HostConfig.NanoCpus}}' '1000000000'
    check Pids '{{.HostConfig.PidsLimit}}' '64'
    check Network '{{.HostConfig.NetworkMode}}' 'none'
    check Binds '{{len .HostConfig.Binds}}' '0'
    check NoHostMounts '{{range .Mounts}}{{if ne .Type "tmpfs"}}{{println .Type}}{{end}}{{end}}' ''
    check NotPrivileged '{{.HostConfig.Privileged}}' 'false'

    docker start -a "$container_id"
    check ExitCode '{{.State.ExitCode}}' '0'
)
