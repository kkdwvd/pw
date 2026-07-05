#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
#
# Copyright (C) 2020 Jakub Kicinski <kuba@kernel.org>

red()
{
  echo -n -e "\e[1;31m$@"
  [ ! -z "$@" ] && echo -n -e "\e[0m"
}

bold()
{
  echo -n -e "\e[1m$@"
  [ ! -z "$@" ] && echo -n -e "\e[0m"
}

normal()
{
  echo -n -e "\e[0m$@"
}

pr_trunc_n()
{
  local len=$1
  local str="$2"

  if [ ${#str} -le $len ]; then
    echo -n "$str"
  else
    echo -n ${str::len - 3}...
  fi
}

date_to_hours()
{
  local past="$1"
  local report_weekend="$2"

  now=$(date +%s)
  was=$(date -d "$past" +%s)

  # Don't count "weekend time"; sow = Second Of the Week
  # Epoch started on Thursday, so 3 day offset.
  ep_off=$(( 3 * 24 * 60 * 60 ))
  week_sec=$(( 7 * 24 * 60 * 60 ))
  week_end=$(( 5 * 24 * 60 * 60 ))

  now_sow=$(( (now+ep_off) % week_sec ))
  was_sow=$(( (was+ep_off) % week_sec ))

  delta=
  if [ $now_sow -ge $was_sow -a $now_sow -le $week_end ]; then
    # No adjustment, both during the same week, and no weekend
    delta=0
  elif [ $now_sow -lt $was_sow ]; then
    # The week has wrapped, cut out 2 days
    delta=$(( -48 * 60 * 60))
  elif [ $now_sow -gt $week_end ]; then
    # It's the weekend now, cut out weekend time
    delta=$(( week_end - now_sow ))
  else
    delta=0
  fi

  if [ "$delta" != "0" -a $was_sow -gt $week_end ]; then
    # Check if posted on the weekend
    delta=$(( delta - (week_end - was_sow)))
  fi

  echo $(( (now - was + delta) / (60 * 60) ))
  if [ ! -z "$report_weekend" ]; then
      echo $((-delta / (60 * 60)))
  fi
}

hours_days_fmt()
{
  local hours="$1"
  local ds hs

  [ $((hours / 24)) -gt 0 ] && ds="$((hours / 24))d"
  [ $((hours % 24)) -gt 0 ] && hs="$((hours % 24))h"

  echo $ds $hs
}

date_to_age()
{
  local hour_cnt=( $(date_to_hours "$1" yes) )
  local hours=${hour_cnt[0]}
  local weekend=${hour_cnt[1]}

  if [ "$weekend" -ne 0 ]; then
      echo "$(hours_days_fmt "$hours") (+$(hours_days_fmt "$weekend"))"
  else
      echo "$(hours_days_fmt "$hours")"
  fi
}

subject_remove_tag()
{
  echo "$@" | sed -e 's/\[.*\] *//'
}

subject_get_tree()
{
  tree=$(echo "$@" |
	   sed -n 's/\[\(.*\)\].*/\1/p' |
	   tr , '\n' |
	   sed -n '/[a-z]$/p')
  echo ${tree:--}
}

pw_series_download_mbox()
{
  local	series_json="$1"
  local out_file=${2:-mbox}

  mbox_url=$(echo "$series_json" | jq -r '.mbox')
  if [ -z "$mbox_url" ] || [ "$mbox_url" = "null" ]; then
    echo "Patchwork series JSON did not contain an mbox URL." >&2
    return 1
  fi
  pw_curl "$mbox_url" > "$out_file"
}

pw_series_print_short()
{
  local series_json="$1"
  local min_age="$2"

  series_subj=$(echo "$series_json" | jq -r '.name')
  patch_subj=$(echo "$series_json" | jq -r '.patches[0].name')
  cover_letter=$(echo "$series_json" | jq -r '.cover_letter')
  cnt=$(echo "$series_json" | jq -r '.patches | length')
  author=$(echo "$series_json" | jq -r '.submitter.name')
  ver=$(echo "$series_json" | jq -r '.version')
  complete=$(echo "$series_json" | jq -r '.received_all')
  date=$(echo "$series_json" | jq -r '.date')

  date="$date UTC"

  name=$(subject_remove_tag "$series_subj")
  tree=$(subject_get_tree "$patch_subj")
  age=$(date_to_age "$date")
  resend=$(echo "$patch_subj" | sed -n 's/.*resend.*/r/Ip')

  bold "By: $author  Age: $age  Tree: $tree  Version: $ver$resend  Patches: $cnt\n"
  if [ "$complete" != true ]; then
      red
      bold
      echo "WARNING: Series is not complete"
      normal
  fi
  dwd=$(basename $PWD)
  if [[ "$tree" =~ ^(net|bpf)(-next)?$ &&
        "$dwd"  =~ ^(net|bpf)(-next)?$ &&
        "$tree" != "$dwd" ]]; then
      red
      bold
      echo "WARNING: Applying to the wrong tree?"
      normal
  fi
  hours=$(date_to_hours "$date")
  if [ -n "$min_age" -a $hours -lt $min_age ]; then
      red
      bold
      echo "WARNING: series posted < ${min_age}h ago, have reviewers had enough time?"
      normal
  fi
  echo "-----"

  if [ "$cover_letter" != "null" ]; then
    bold
    pr_trunc_n 78 "$name"
    normal "\n"
  fi

  echo "$series_json" |
    jq -r '.patches[].name' |
    while read -r patch_subj; do
      patch_name=$(subject_remove_tag "$patch_subj")
      echo -n "  "
      pr_trunc_n 77 "$patch_name"
      echo
    done

  echo
}

#######################

pw_curl()
{
  curl -fsSL "$@"
}

pw_get_server()
{
  local srv="${PW_SERVER_OVERRIDE:-$(git config --get pw.server)}"

  if [ -z "$srv" ]; then
    echo "Patchwork server is not configured. Set git config pw.server or use -c with a full Patchwork URL." >&2
    return 1
  fi

  echo "${srv%/}"
}

pw_fetch_json()
{
  local srv="$1"
  local path="$2"
  local json=""

  if [[ "$srv" == */api/* ]]; then
    pw_curl "$srv/$path"
    return $?
  fi

  if json=$(pw_curl "$srv/$path" 2>/dev/null); then
    printf '%s\n' "$json"
    return 0
  fi

  if json=$(pw_curl "$srv/api/1.2/$path" 2>/dev/null); then
    printf '%s\n' "$json"
    return 0
  fi

  echo "Failed to fetch Patchwork metadata: tried $srv/$path and $srv/api/1.2/$path" >&2
  return 1
}

pw_git_identity()
{
  local name email

  name=$(git config --global --includes --get user.name 2>/dev/null ||
	 git config --get user.name 2>/dev/null ||
	 true)
  email=$(git config --global --includes --get user.email 2>/dev/null ||
	  git config --get user.email 2>/dev/null ||
	  true)

  [ -n "$name" ] && [ -n "$email" ] || return 1
  printf '%s\n%s\n' "$name" "$email"
}

pw_git_with_user_identity()
{
  local ident name email

  if ident=$(pw_git_identity); then
    name=$(printf '%s\n' "$ident" | sed -n '1p')
    email=$(printf '%s\n' "$ident" | sed -n '2p')
    GIT_AUTHOR_NAME="$name" \
    GIT_AUTHOR_EMAIL="$email" \
    GIT_COMMITTER_NAME="$name" \
    GIT_COMMITTER_EMAIL="$email" \
      "$@"
    return
  fi

  "$@"
}

mbox_from_series()
{
  srv=$(pw_get_server) || return 1

  if ! series_json=$(pw_fetch_json "$srv" "series/$1/"); then
    return 1
  fi

  pw_series_print_short "$series_json" "$2"
  pw_series_download_mbox "$series_json" mbox.i
}
