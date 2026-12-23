# Daniel zsh: decrypt typing animation, like fastfetch | tte decrypt
HISTFILE=~/.zsh_history
HISTSIZE=10000
SAVEHIST=10000
setopt HIST_IGNORE_DUPS SHARE_HISTORY
bindkey -e

autoload -Uz compinit && compinit
zmodload zsh/zselect 2>/dev/null
zmodload zsh/datetime 2>/dev/null
typeset -gF _last_key=0

PROMPT='%F{#b01212}%n@%m%f %F{#d8d8dc}%~%f %F{#ff2a2a}❯%f '

# --- decrypt typing -------------------------------------------------
typeset -ga _cipher=(a b c d e f 0 1 2 3 4 5 6 7 8 9 '#' '%' '@' '*' '+' '=' '<' '>' '/' '\' '|' '!' '?' '▓' '▒' '░' '█' 'Ξ' 'Δ' 'Ω' 'Ж' 'Д' 'Ф' 'Я')
_decrypt_char() {
  print -rn -- "${_cipher[RANDOM % ${#_cipher} + 1]}"
}

# Typing: NO sleep, NO text mutation (both caused repeated letters on
# Daniel's laptop). The tail of the command just glows red bold while
# typing; scramble animation lives on paste / Enter / backspace.
decrypt-self-insert() {
  _last_key=$EPOCHREALTIME
  LBUFFER+=$KEYS
  local len=${#LBUFFER} tail=6
  (( tail > len )) && tail=len
  region_highlight=("$(( len - tail )) $len fg=#ff2a2a,bold")
}
zle -N self-insert decrypt-self-insert

# backspace: plain, no animation (scramble corrupted buffer)
# paste: whole text lands as cipher, then decrypts left to right
decrypt-bracketed-paste() {
  local content
  zle .bracketed-paste -N content
  if (( ${#content} > 300 )); then
    LBUFFER+=$content
    return
  fi
  local start=$CURSOR i cipher=''
  for (( i = 1; i <= ${#content}; i++ )); do
    if [[ ${content[i]} == ' ' || ${content[i]} == $'\n' ]]; then
      cipher+=' '
    else
      cipher+=${_cipher[RANDOM % ${#_cipher} + 1]}
    fi
  done
  LBUFFER+=$cipher
  region_highlight=("$start $CURSOR fg=#ff2a2a,bold")
  zle -R
  zselect -t 6 2>/dev/null
  local step=$(( ${#content} / 12 + 1 )) pos
  for (( pos = 1; pos <= ${#content}; pos += step )); do
    BUFFER[start+pos,start+pos+step-1]=${content[pos,pos+step-1]}
    zle -R
    zselect -t 2 2>/dev/null
  done
  region_highlight=()
  BUFFER[start+1,start+${#content}]=$content
  CURSOR=$(( start + ${#content} ))
}
zle -N bracketed-paste decrypt-bracketed-paste

# Enter: command scrambles once before it runs
decrypt-accept-line() {
  region_highlight=()
  if [[ -n $BUFFER ]]; then
    local saved=$BUFFER cipher='' i
    for (( i = 1; i <= ${#BUFFER}; i++ )); do
      if [[ ${BUFFER[i]} == ' ' ]]; then cipher+=' '; else cipher+=${_cipher[RANDOM % ${#_cipher} + 1]}; fi
    done
    BUFFER=$cipher
    region_highlight=("0 ${#BUFFER} fg=#ff2a2a,bold")
    zle -R
    zselect -t 7 2>/dev/null
    BUFFER=$saved
    region_highlight=()
    zle -R
  fi
  zle .accept-line
}
zle -N accept-line decrypt-accept-line

# --- animated output ------------------------------------------------
# tte animates a complete text, so output goes through wrappers:
#   fxrun <command...>   any command, output decrypts
#   ff                   fastfetch decrypt
#   ll                   ls -la decrypt
unalias ll ff fxrun 2>/dev/null
fxrun() { "$@" 2>&1 | tte decrypt --typing-speed 22 --ciphertext-colors 5a0d0d b01212 ff2a2a --final-gradient-stops ff2a2a b01212 --final-gradient-steps 12; }
ff() { fastfetch | tte decrypt --typing-speed 22 --ciphertext-colors 5a0d0d b01212 ff2a2a --final-gradient-stops ff2a2a b01212 --final-gradient-steps 12; }
ll() { ls -la "$@" | tte decrypt --typing-speed 22 --ciphertext-colors 5a0d0d b01212 ff2a2a --final-gradient-stops ff2a2a b01212 --final-gradient-steps 12; }

# animated fastfetch on shell start
if [[ -o interactive && $TERM == *kitty* ]] && (( $+commands[tte] && $+commands[fastfetch] )); then
  fastfetch | tte decrypt --typing-speed 22 --ciphertext-colors 5a0d0d b01212 ff2a2a --final-gradient-stops ff2a2a b01212 --final-gradient-steps 12
fi
