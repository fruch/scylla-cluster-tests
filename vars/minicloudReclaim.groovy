#!groovy

// Reclaim disk on a long-lived Jenkins agent running minicloud builds.
//
// Cloud builders die after their build, so nothing in SCT cleans a workspace up: `--logdir $(pwd)`
// leaves a <test-id>/ tree behind, plus ./latest and ~/.cache/minicloud/{instances,amis}. On an
// agent that lives for months that accumulates until the disk fills.
//
// Called TWICE per build, deliberately:
//
//   minicloudReclaim()             at build start - sweeps what earlier builds left (the workspace
//                                  part through workspaceReclaim(), which also clears a stale
//                                  ./sct_runner_ip before any stage can act on it)
//   minicloudReclaim(atEnd: true)  at build end - this build's own container, then `minicloud
//                                  cleanup` for the guest state, so the agent is left clean for
//                                  whoever runs next. A shared agent
//                                  also serves scylla builds and dtest, and those jobs know
//                                  nothing about minicloud, so they will never clean up after it.
//
// The end-of-build pass deliberately keeps the log tree: collect-logs has already uploaded it to
// S3/Argus, but leaving it on the box for a few days is the one real advantage a static agent has
// for post-mortem. The start-of-build sweep ages it out.
//
// Everything under the minicloud state dir (instances/, amis/) is written by the minicloud
// container, which runs as root, so the agent user gets "Permission denied" on every file in it.
// Those entries are deleted as root through a throwaway container running the minicloud image
// (always already on the agent: a build pulled it to run the emulator), with only the state dir
// mounted. Anything that still could not be removed is reported with a WARNING rather than
// swallowed - a silent failure here is how one agent grew 1.7 TB of guest disks (SCT-1116).
//
// What is deliberately NOT touched:
//   docker images   the host is shared with scylla builds and dtest and the RelEng team manage
//                   image retention their own way; not even a dangling-only prune here, since
//                   "dangling" includes layers those jobs are mid-way through building
//   minicloud0      the host TUN device; recreating it needs sudo we would rather not have
def call(Map args = [:]) {
    // Log trees and guest state age out after a few days. The AMI/image cache is aged by LAST USE
    // (atime) instead, because only some of it is ever reused: a Scylla image is a daily master
    // build or a base release, and a weekly job rarely meets the same one twice, while the stock
    // distro images (Ubuntu and friends) are what the next week's runs boot again - and rebuilding
    // one is tens of minutes. Two weeks of no use lets a weekly job miss one Friday on this agent
    // (they float across the minipcs) and still find its image.
    def keepDays = args.get('keepDays', 3)
    def keepImageDays = args.get('keepImageDays', 14)
    // ...and a size cap on top, least recently used first: the TTL alone lets a burst of daily
    // master images fill the disk well inside the TTL. 50 GiB keeps the distro images of the
    // daily artifacts lab jobs. It is the default, not a job option: every minicloud build
    // on the agent applies it, the upgrade builds too, so a smaller value in one job would evict
    // the images of the others.
    def maxImageCacheGiB = args.get('maxImageCacheGiB', 50)
    def atEnd = args.get('atEnd', false)

    if (!atEnd) {
        // The log trees, ./latest, coredump archives and a stale ./sct_runner_ip
        workspaceReclaim(keepDays: keepDays)
    }

    sh """#!/bin/bash
# Reclaiming is best-effort: a build must never fail because an old file could not be removed.
set +e
set -x

STATE_DIR="\${SCT_MINICLOUD_STATE_DIR:-\${HOME}/.cache/minicloud}"
STATE_DIR="\${STATE_DIR/#\\~/\${HOME}}"

# the container of this build: minicloud-<slot> in a slot, else minicloud. The rule is
# get_minicloud_slot in sdcm/utils/minicloud/endpoint.py.
NAME="minicloud\${SCT_MINICLOUD_SLOT:+-\$SCT_MINICLOUD_SLOT}"
EXPORTER="\${NAME}-node-exporter"

# running_minicloud [name]: the running minicloud containers other than [name], one per line. The
# exporters (minicloud-node-exporter, minicloud-<slot>-node-exporter) do not match the pattern.
running_minicloud() {
    docker ps --format '{{.Names}}' 2>/dev/null | grep -E '^minicloud(-[0-9]+)?\$' | grep -vxF "\${1:-}"
}

# An image to delete root-owned state with: the one the running container uses, else the build's
# override, else the pinned default, else any minicloud image already on the agent. Restricted to
# local images (--pull never below) - reclaim must not start a multi-GiB pull.
RECLAIM_IMAGE=""
for candidate in \
        "\$(docker inspect "\${NAME}" --format '{{.Config.Image}}' 2>/dev/null)" \
        "\${SCT_MINICLOUD_DOCKER_IMAGE}" \
        "\$(awk '\$1 == "image:" {print \$2; exit}' defaults/docker_images/minicloud/values_minicloud.yaml 2>/dev/null)" \
        \$(docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '^(ghcr\\.io/scylladb|scylladb)/minicloud:') ; do
    if [[ -n "\${candidate}" ]] && docker image inspect "\${candidate}" >/dev/null 2>&1 ; then
        RECLAIM_IMAGE="\${candidate}"
        break
    fi
done
echo "deleting minicloud state as root via: \${RECLAIM_IMAGE:-<no local minicloud image - as the agent user>}"

RECLAIM_FAILED=0

# remove <dir> <entries of dir...>: delete them as root, and report any that survive.
remove() {
    local dir="\$1"
    shift
    local targets=("\$@")
    [[ \${#targets[@]} -gt 0 ]] || return 0
    printf 'reclaiming %s\\n' "\${targets[@]}"

    # Mounted at its own path, so the targets mean the same thing inside the container.
    if [[ -n "\${RECLAIM_IMAGE}" ]] ; then
        docker run --rm --pull never --network none --user root --entrypoint rm \
            -v "\${STATE_DIR}:\${STATE_DIR}" "\${RECLAIM_IMAGE}" -rf -- "\${targets[@]}"
    fi
    # Also the fallback when there is no image, and harmless after a successful root pass.
    rm -rf -- "\${targets[@]}" 2>/dev/null

    # Checked against the selected entries, not by re-running find: a partial delete bumps a
    # directory's mtime, so an age-based re-scan would stop seeing exactly the entries that failed.
    local leftovers=()
    for target in "\${targets[@]}" ; do
        [[ -e "\${target}" || -L "\${target}" ]] && leftovers+=("\${target}")
    done
    if [[ \${#leftovers[@]} -gt 0 ]] ; then
        RECLAIM_FAILED=1
        set +x
        echo "WARNING: minicloudReclaim could not remove \${#leftovers[@]} entr(y/ies) under \${dir} - clear them as root:"
        du -sh "\${leftovers[@]}" 2>/dev/null || printf '  %s\\n' "\${leftovers[@]}"
        set -x
    fi
}

# reclaim <subdir of the state dir> [find predicates...]: delete its top-level entries that match.
reclaim() {
    local dir="\${STATE_DIR}/\$1"
    shift
    [[ -d "\${dir}" ]] || return 0
    local targets
    mapfile -t targets < <(find "\${dir}" -mindepth 1 -maxdepth 1 "\$@" 2>/dev/null)
    remove "\${dir}" "\${targets[@]}"
}

if [[ "${atEnd}" == "true" ]] ; then
    # This build's own leftovers. The container first: it pins the qcow2 overlays under
    # instances/. A graceful stop lets minicloud stop its guests and remove their instance dirs.
    docker ps -a --filter 'name=minicloud' --format '{{.Names}} {{.Status}}' 2>/dev/null
    docker stop -t 120 "\${NAME}" 2>/dev/null
    docker rm -f "\${NAME}" "\${EXPORTER}" 2>/dev/null
    # remove what a crash or a kill left in instances/ and s3/. All slots share these directories, so
    # minicloud cleanup refuses with "stop it first" while another minicloud still uses them.
    if [[ -n "\${RECLAIM_IMAGE}" ]] ; then
        cleanup_out="\$(docker run --rm --pull never --network none --user root \
            -v "\${STATE_DIR}:/root/.cache/minicloud" "\${RECLAIM_IMAGE}" cleanup 2>&1)"
        cleanup_rc=\$?
        [[ -n "\${cleanup_out}" ]] && echo "\${cleanup_out}"
        if [[ \${cleanup_rc} -eq 1 && "\${cleanup_out}" == *"stop it first"* ]] ; then
            echo "another minicloud uses \${STATE_DIR}: the last build to end sweeps it"
        elif [[ \${cleanup_rc} -eq 2 ]] ; then
            echo "WARNING: \${RECLAIM_IMAGE} has no 'minicloud cleanup' (older than 0.15.0). The next start-of-build pass sweeps instances/"
        elif [[ \${cleanup_rc} -ne 0 ]] ; then
            RECLAIM_FAILED=1
            echo "WARNING: minicloud cleanup failed (exit \${cleanup_rc}). See its output above"
        fi
    else
        echo "WARNING: no local minicloud image to run 'minicloud cleanup'. The next start-of-build pass sweeps instances/"
    fi
    rm -fv ./sct_runner_ip
else
    # without a slot every build uses the name minicloud, so a running container with that name is
    # not ours. Stop here, before the docker rm below removes it.
    if [[ -z "\${SCT_MINICLOUD_SLOT}" ]] && running_minicloud | grep -qx minicloud ; then
        set +x
        echo "ERROR: a minicloud container runs on this agent (another build with minicloud_slots off, or a kept cluster). This build cannot use the agent. Remove a kept cluster by hand: docker rm -f minicloud"
        exit 1
    fi

    # A container left by an aborted build, first for the same reason as above: its guests hold
    # their disks open. Removed by NAME, never via `docker container prune`: the host is
    # explicitly shared, and a host-wide prune would take other jobs' stopped containers with it.
    # in a slot the executor, and so the slot, is this build's: its leftover is no other build's.
    docker ps -a --filter 'name=minicloud' --format '{{.Names}} {{.Status}}' 2>/dev/null
    docker rm -f "\${NAME}" "\${EXPORTER}" 2>/dev/null

    # All slots share instances/ and amis/, and the guests of a running minicloud use files in both.
    # So sweep them only when no minicloud runs on the agent.
    running="\$(running_minicloud | tr '\\n' ' ')"
    if [[ -n "\${running}" ]] ; then
        echo "minicloud runs on this agent (\${running% }): instances/ and the image cache are left as they are"
    fi

    # Guest state an aborted build never got to clean.
    [[ -z "\${running}" ]] && reclaim instances -mtime +${keepDays}

    # Evict images by last use, then by size (keepImageDays, maxImageCacheGiB). Skip *.tmp downloads
    # and *.lock files: without its lock file, two minicloud processes could take the same lock.
    AMI_CACHE="\${STATE_DIR}/amis"
    if [[ -z "\${running}" && -d "\${AMI_CACHE}" ]] ; then
        # Aged by last READ (-atime), not by download (-mtime): every boot reads the qcow2 as a
        # backing file, so an image in weekly use stays, where -mtime evicted it a fixed time after
        # its download however often it was used (SCT-1145). relatime still refreshes atime once a
        # day on read. noatime freezes atime at download time, which quietly turns all of this back
        # into download-age eviction - say so where it will be seen rather than guess around it.
        if findmnt -no OPTIONS -T "\${AMI_CACHE}" 2>/dev/null | tr ',' '\\n' | grep -qx noatime ; then
            echo "WARNING: \${AMI_CACHE} is on a noatime mount - image cache eviction falls back to download age"
        fi
        reclaim amis -atime +${keepImageDays} ! -name '*.lock' ! -name '*.tmp'
        # a *.tmp older than a day is a crashed download: no minicloud runs now to finish it
        reclaim amis -name '*.tmp' -mmin +1440

        # Then hold it under maxImageCacheGiB, least recently read first. The victims are picked up
        # front and removed in one pass: re-measuring after each delete would spin forever on an
        # entry that cannot be removed.
        max_kib=\$(( ${maxImageCacheGiB} * 1024 * 1024 ))
        # only the entries that eviction can remove count against the cap
        used_kib=\$(find "\${AMI_CACHE}" -mindepth 1 -maxdepth 1 ! -name '*.lock' ! -name '*.tmp' -exec du -sk {} + 2>/dev/null | awk '{s += \$1} END {print s + 0}')
        evict=()
        while read -r _ entry ; do
            (( \${used_kib:-0} > max_kib )) || break
            evict+=("\${entry}")
            entry_kib=\$(du -sk "\${entry}" 2>/dev/null | cut -f1)
            used_kib=\$(( used_kib - \${entry_kib:-0} ))
        done < <(find "\${AMI_CACHE}" -maxdepth 1 -mindepth 1 ! -name '*.lock' ! -name '*.tmp' -printf '%A@ %p\\n' 2>/dev/null | sort -n)
        if [[ \${#evict[@]} -gt 0 ]] ; then
            echo "image cache over ${maxImageCacheGiB}GiB, evicting \${#evict[@]} least recently used entr(y/ies)"
            remove "\${AMI_CACHE}" "\${evict[@]}"
        fi
    fi
fi

if [[ "\${RECLAIM_FAILED}" == "1" ]] ; then
    echo "WARNING: minicloudReclaim left minicloud state behind - see the WARNING lines above"
fi

echo "--- free space after reclaim ---"
df -h "\${HOME}" . 2>/dev/null
exit 0
"""
}
