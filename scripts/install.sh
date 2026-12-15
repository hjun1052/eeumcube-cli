#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/hjun1052/eeumcube-cli.git"
INSTALL_DIR="${EEUM_INSTALL_DIR:-$HOME/.local/share/eeumcube-cli}"
BIN_DIR="${EEUM_BIN_DIR:-$HOME/.local/bin}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "오류: python3 (3.9+)가 필요합니다." >&2
  exit 1
fi

mkdir -p "$(dirname "$INSTALL_DIR")" "$BIN_DIR"

if [ -d "$INSTALL_DIR/.git" ]; then
  echo "기존 설치 업데이트 중: $INSTALL_DIR"
  git -C "$INSTALL_DIR" pull --ff-only
else
  echo "eeumcube-cli 클론 중: $INSTALL_DIR"
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi

chmod +x "$INSTALL_DIR/bin/eeum"
ln -sfn "$INSTALL_DIR/bin/eeum" "$BIN_DIR/eeum"

echo ""
echo "설치 완료: $BIN_DIR/eeum"
"$BIN_DIR/eeum" --version
echo ""
if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
  echo "안내: PATH에 $BIN_DIR 이 없으면 셸 설정에 추가하세요:"
  echo "  export PATH=\"$BIN_DIR:\$PATH\""
fi
