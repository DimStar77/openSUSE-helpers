#!/bin/bash

# Optional: path to a persistent src.opensuse.org:openSUSE/Factory.git checkout, reused accross runs
# If unset, a temporary clone is used and removed afterwards.
# FACTORY_DIR=~/Git/Factory-gitea

START_EPOCH=$(date +%s)
START_TIME=$(date '+%Y-%m-%d %H:%M:%S')

print_timing() {
  local end_epoch end_time elapsed
  end_epoch=$(date +%s)
  end_time=$(date '+%Y-%m-%d %H:%M:%S')
  elapsed=$((end_epoch - START_EPOCH))
  printf 'End time:     %s\n' "$end_time"
  printf 'Elapsed time: %02d:%02d:%02d (%ds)\n' \
    $((elapsed / 3600)) $(((elapsed % 3600) / 60)) $((elapsed % 60)) "$elapsed"
}
trap print_timing EXIT

echo "Start time:   $START_TIME"

if ! type -p devel_update.sh 2>/dev/null; then
  echo '*****************************************'
  echo 'devel_update.sh script not found in $PATH'
  echo.
  echo 'Add the script in the $PATH like this'
  echo 'export PATH="$HOME/Git/openSUSE-release-tools:$PATH"'
  echo '*****************************************'
  echo 'For now, this is a warning only'
fi

if ! osc staging lock -m "Factory accept bot"; then
   echo "Cannot aquire lock - please try again later"
   exit 1
fi

today=$(date +%Y%m%d)
REGEXP="(<value>)\K.*(?=</value>)"

stdver=$(osc api /source/openSUSE:Factory/_attribute/OSRT:ProductVersion | grep -Po $REGEXP)

if [ $today -le $stdver ]; then
    echo "openSUSE:Factory has already been accepted today - current snapshot build: $stdver"
    osc staging unlock
    exit 1
fi

openqa=$(osc  meta attribute openSUSE:Factory -a  OSRT:ToTestManagerStatus | awk '/testing/ {print $2}' | tr -d \')

if [ "$stdver" -ne "$openqa" ]; then
    echo "$stdver did not yet move over to openQA - please wait..."
    osc staging unlock
    exit 1
fi

if type -p devel_update.sh 2>/dev/null; then
  if [ -n "$FACTORY_DIR" ]; then
    # Reuse a persistent Factory checkout (set FACTORY_DIR to enable)
    if [ ! -d "$FACTORY_DIR/.git" ]; then
      git clone gitea@src.opensuse.org:openSUSE/Factory.git "$FACTORY_DIR"
    else
      git -C "$FACTORY_DIR" pull --ff-only
    fi

    pushd "$FACTORY_DIR/pkgs/_meta" || exit 1
      devel_update.sh syncnewpackages
      git commit devel_packages -m "Update devel project for new packages on $today"
      git push
    popd
  else
    MKTEMP=$(mktemp -d)
    pushd $MKTEMP
      git clone gitea@src.opensuse.org:openSUSE/Factory.git
      pushd Factory/pkgs/_meta
        devel_update.sh syncnewpackages
        git commit devel_packages -m "Update devel project for new packages on $today"
        git push
      popd
    popd
    rm -rf "$MKTEMP"
  fi
else
  echo "devel_update.sh not found in \$PATH - skipping sync of devel_packages for new packages"
fi

osc staging --wipe-cache list --supersede
osc staging --wipe-cache list --supersede --project openSUSE:Factory:NonFree
osc staging adi
osc staging adi --project openSUSE:Factory:NonFree

# First accept NonFree; after accepting OSS, there is a chance that NonFree stagings already start building again
osc staging accept --project openSUSE:Factory:NonFree
osc staging accept

osc staging unlock
