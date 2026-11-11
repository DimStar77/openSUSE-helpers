# Bash completion for geckopit, geckopit-cli, and geckopit-upgrade
# Supports option completion, profile completion, branch completion,
# and intelligent package completion from local workspace and cache.

_geckopit_get_profiles() {
    python3 -c "
import json, os
p = os.path.expanduser('~/.config/geckopit.json')
if os.path.isfile(p):
    try:
        d = json.load(open(p))
        profs = list(d.get('workspaces', {}).keys()) + list(d.get('profiles', {}).keys())
        print(' '.join(profs))
    except Exception:
        pass
" 2>/dev/null
}

_geckopit_get_packages() {
    python3 -c "
import json, os, glob

pkgs = set()

# 1. From current directory subdirectories with .spec
for s in glob.glob('*/*.spec'):
    pkgs.add(os.path.basename(os.path.dirname(s)))

# 2. From .gitmodules if present
if os.path.isfile('.gitmodules'):
    try:
        import subprocess
        out = subprocess.run(['git', 'config', '--file', '.gitmodules', '--get-regexp', 'path'], capture_output=True, text=True).stdout
        for line in out.splitlines():
            pts = line.split()
            if len(pts) >= 2:
                pkgs.add(pts[1])
    except Exception:
        pass

# 3. From cached package_data
cache_dir = os.path.expanduser('~/.cache/geckopit')
if os.path.isdir(cache_dir):
    for cf in glob.glob(os.path.join(cache_dir, 'cache_*.json')):
        try:
            d = json.load(open(cf))
            for k in d.get('package_data', {}).keys():
                pkgs.add(k)
        except Exception:
            pass

# 4. From active workspace paths in ~/.config/geckopit.json
conf_file = os.path.expanduser('~/.config/geckopit.json')
if os.path.isfile(conf_file):
    try:
        d = json.load(open(conf_file))
        act = d.get('active_workspace') or d.get('active_profile') or ''
        ws = d.get('workspaces', {}).get(act) or d.get('profiles', {}).get(act) or {}
        for p in (ws.get('unstable_path'), ws.get('stable_path')):
            if p and os.path.isdir(p):
                for s in glob.glob(os.path.join(p, '*/*.spec')):
                    pkgs.add(os.path.basename(os.path.dirname(s)))
        scratch = d.get('scratch_dir')
        if scratch:
            scratch = os.path.expanduser(scratch)
            if os.path.isdir(scratch):
                for s in glob.glob(os.path.join(scratch, '*/*.spec')):
                    pkgs.add(os.path.basename(os.path.dirname(s)))
    except Exception:
        pass

print(' '.join(sorted(pkgs)))
" 2>/dev/null
}

_geckopit_get_patches() {
    local cur_pkg="$1"
    python3 -c "
import glob, os, sys

pkg = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else '.'
search_dir = pkg if os.path.isdir(pkg) else '.'
patches = [os.path.basename(p) for p in glob.glob(os.path.join(search_dir, '*.patch'))]
print(' '.join(sorted(patches)))
" "$cur_pkg" 2>/dev/null
}

_geckopit_get_upgrade_targets() {
    local cur_pkg="$1"
    python3 -c "
import json, os, sys, glob

pkg = sys.argv[1] if len(sys.argv) > 1 else ''
targets = set(['@PARENT_TAG@'])

cache_dir = os.path.expanduser('~/.cache/geckopit')
if os.path.isdir(cache_dir):
    for cf in glob.glob(os.path.join(cache_dir, 'cache_*.json')):
        try:
            d = json.load(open(cf))
            pkg_data = d.get('package_data', {})
            data = pkg_data.get(pkg) or pkg_data.get(os.path.basename(os.path.abspath(pkg or '.')))
            if data:
                ver = data.get('version', {})
                for k in ('upstream_latest', 'upstream_stable'):
                    v = ver.get(k)
                    if v and v not in ('—', 'N/A'):
                        targets.add(v)
        except Exception:
            pass

print(' '.join(sorted(targets)))
" "$cur_pkg" 2>/dev/null
}

_geckopit_get_prs() {
    local cur_pkg="$1"
    python3 -c "
import json, os, sys, glob

pkg = sys.argv[1] if len(sys.argv) > 1 else ''
prs = set()

if not pkg:
    pkg = os.path.basename(os.getcwd())

cache_dir = os.path.expanduser('~/.cache/geckopit')
if os.path.isdir(cache_dir):
    for cf in glob.glob(os.path.join(cache_dir, 'cache_*.json')):
        try:
            d = json.load(open(cf))
            pkg_data = d.get('package_data', {})
            data = pkg_data.get(pkg)
            if data:
                pr = data.get('pr', {})
                num = pr.get('number')
                if num:
                    prs.add(str(num))
        except Exception:
            pass

print(' '.join(sorted(prs)))
" "$cur_pkg" 2>/dev/null
}

_geckopit_get_ignored_versions() {
    local cur_pkg="$1"
    python3 -c "
import json, os, sys

pkg = sys.argv[1] if len(sys.argv) > 1 else ''
if not pkg:
    pkg = os.path.basename(os.getcwd())

p = os.path.expanduser('~/.config/geckopit.json')
vers = set(['all'])
if os.path.isfile(p):
    try:
        d = json.load(open(p))
        act = d.get('active_workspace') or d.get('active_profile') or 'Default'
        ws = d.get('workspaces', {}).get(act) or d.get('profiles', {}).get(act) or {}
        ign = ws.get('ignored_versions') or ws.get('ignored_unstable_versions') or {}
        raw = ign.get(pkg) or ign.get(os.path.basename(pkg))
        if raw:
            for item in str(raw).split(','):
                item = item.strip()
                if item:
                    vers.add(item)
    except Exception:
        pass

print(' '.join(sorted(vers)))
" "$cur_pkg" 2>/dev/null
}

_geckopit_completion() {
    local cur prev words cword
    if type _init_completion >/dev/null 2>&1; then
        _init_completion || return
    else
        COMPREPLY=()
        cur="${COMP_WORDS[COMP_CWORD]}"
        prev="${COMP_WORDS[COMP_CWORD-1]}"
    fi

    local options="--all -a --audit-deps -d --bash-completion --branch -b --branch-package --branch-pkg --check-patches --check-pool --check-setup --commit -c --dest-dir --docs --dry-run -n --fetch --fix-deps --force -f --fork --forward --guide --help -h --ignore --include-not-in-pool --jobs -j --list-ignored --list-prs --merge-pr --message -m --no-build --no-commit --no-edit --no-pool --no-pr --no-service --not-in-pool --outdated --package --pending-requests --pending-sr --pr -p --profile --prune --rebase-patch --setup --shell --sle --squash --stream --submit --supersede --sync -s --target-project -t --todo --unignore --upgrade -u --verbose --version -v --yes -y"
    local branches="factory next stable unstable"
    local streams="factory leap-16.1 leap-16.0"

    case "$prev" in
        --merge-pr)
            local cand_pkg=""
            for w in "${COMP_WORDS[@]}"; do
                if [[ "$w" != -* && "$w" != "geckopit"* && "$w" != "$cur" ]]; then
                    cand_pkg="$w"
                    break
                fi
            done
            local pr_targets=$(_geckopit_get_prs "$cand_pkg")
            COMPREPLY=( $(compgen -W "$pr_targets" -- "$cur") )
            return 0
            ;;
        -b|--branch|-v|--version)
            COMPREPLY=( $(compgen -W "$branches" -- "$cur") )
            return 0
            ;;
        --stream)
            COMPREPLY=( $(compgen -W "$streams" -- "$cur") )
            return 0
            ;;
        -j|--jobs)
            COMPREPLY=( $(compgen -W "4 8 16 32" -- "$cur") )
            return 0
            ;;
        -p|--profile)
            local profiles=$(_geckopit_get_profiles)
            COMPREPLY=( $(compgen -W "$profiles" -- "$cur") )
            return 0
            ;;
        --package|--fork|--branch-pkg|--branch-package|--prune|--submit)
            local packages=$(_geckopit_get_packages)
            COMPREPLY=( $(compgen -W "$packages" -- "$cur") )
            return 0
            ;;
        --dest-dir)
            COMPREPLY=( $(compgen -d -- "$cur") )
            return 0
            ;;
        --rebase-patch)
            local cand_pkg=""
            for w in "${COMP_WORDS[@]}"; do
                if [[ "$w" != -* && "$w" != "geckopit"* && "$w" != "$cur" ]]; then
                    cand_pkg="$w"
                    break
                fi
            done
            local patches=$(_geckopit_get_patches "$cand_pkg")
            COMPREPLY=( $(compgen -W "$patches" -- "$cur") )
            return 0
            ;;
        -u|--upgrade)
            local cand_pkg=""
            for w in "${COMP_WORDS[@]}"; do
                if [[ "$w" != -* && "$w" != "geckopit"* && "$w" != "$cur" ]]; then
                    cand_pkg="$w"
                    break
                fi
            done
            local up_targets=$(_geckopit_get_upgrade_targets "$cand_pkg")
            COMPREPLY=( $(compgen -W "$up_targets" -- "$cur") )
            return 0
            ;;
        --ignore)
            local cand_pkg=""
            for w in "${COMP_WORDS[@]}"; do
                if [[ "$w" != -* && "$w" != "geckopit"* && "$w" != "$cur" ]]; then
                    cand_pkg="$w"
                    break
                fi
            done
            local up_targets=$(_geckopit_get_upgrade_targets "$cand_pkg")
            COMPREPLY=( $(compgen -W "$up_targets" -- "$cur") )
            return 0
            ;;
        --unignore)
            local cand_pkg=""
            for w in "${COMP_WORDS[@]}"; do
                if [[ "$w" != -* && "$w" != "geckopit"* && "$w" != "$cur" ]]; then
                    cand_pkg="$w"
                    break
                fi
            done
            local ign_targets=$(_geckopit_get_ignored_versions "$cand_pkg")
            COMPREPLY=( $(compgen -W "$ign_targets" -- "$cur") )
            return 0
            ;;
    esac

    if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "$options" -- "$cur") )
        return 0
    fi

    local packages=$(_geckopit_get_packages)
    COMPREPLY=( $(compgen -W "$packages $branches" -- "$cur") )
    return 0
}

complete -F _geckopit_completion geckopit-cli
complete -F _geckopit_completion geckopit
complete -F _geckopit_completion geckopit-upgrade
complete -F _geckopit_completion git-vc
