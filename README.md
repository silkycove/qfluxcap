# qfluxcap (2026 Sense HAT Edition)

IBM Quantum Platform（無償 Open Plan）の実機量子コンピュータおよびローカルシミュレータの演算結果を、Raspberry Pi Sense HAT の 8×8 RGB LED マトリクス上で「バック・トゥ・ザ・フューチャー」のフラックスキャパシタ風に可視化するプロジェクトです。

ヘッドレス・スタンドアロン運用を想定しており、電源投入で自動起動し、Sense HAT のジョイスティックだけで「実機 / シミュレータ切替」「量子回路の選択」「安全なシャットダウン」を完結できます。

> **旧バージョンについて:** 2021年公開の自作 LED 基板・旧 Qiskit 版は Git タグ `v1.0-legacy-2021` から参照できます。

## 動作環境

* **ハードウェア**: Raspberry Pi 3B / 4B、Raspberry Pi Sense HAT
* **OS**: Raspberry Pi OS (64-bit / Debian 13 Trixie 以降)
  * ※ Qiskit 2.x の事前ビルド済みパッケージ（`aarch64`）を利用するため 64-bit OS 必須。Pi 3B（RAM 1GB）では **Lite (64-bit)** を推奨します。
* **Python**: Python 3.13（OS 標準）
* **量子環境**: Qiskit 2.x / `qiskit-ibm-runtime`（IBM Quantum Platform Open Plan 対応）

## 搭載している 3 量子ビット回路と表示の見方

8×8 LED 上の Y 字 3 アーム（左上=`q0`、右上=`q1`、下=`q2`）に対し、測定結果のビット `0` を**シアン**、ビット `1` を**オレンジゴールド**として出現比率に応じて再生します。

| アイコン | 回路名 | 内容と LED 上の見え方 |
| :--- | :--- | :--- |
| **S** (シアン) | **重ね合わせ (Superposition)** | 3 量子ビットすべてにアダマールゲート（`H`）を適用。3 本のアームが独立して 50% ずつ青とオレンジゴールドに変化します。 |
| **E** (ゴールド) | **量子もつれ (GHZ 状態)** | `\|000⟩` と `\|111⟩` の重ね合わせ。3 本のアームが連動して「全青」または「全オレンジゴールド」で流れます（実機ではノイズにより稀に 1 本だけ色が変わります）。 |
| **T** (マゼンタ) | **量子テレポーテーション** | 送信元 `q0` の状態 `\|1⟩` をベルペア経由で `q2` へ転送（遅延測定・コヒーレント補正回路）。左上・右上は 50% ずつランダムに変化する一方、下のアーム（`q2`）だけが常にオレンジゴールドとして現れます。 |

**状態インジケータ:**
* **オレンジ色の遅いフラックス**: IBM 実機のキュー待機中（`QUEUED`）
* **紫色の高速フラックス**: 演算実行中（`RUNNING`）
* **白フラッシュ**: 演算完了・結果表示への遷移

## ジョイスティック操作

メニュー画面では上段に選択アイコン、最下行（8行目）に実行モードバー（左下緑=`SIM` / 右下赤橙=`REAL`）を表示します。

| 操作 | メニュー画面 | 結果表示中 | 実機キュー待機中 |
| :--- | :--- | :--- | :--- |
| **← / →** | 項目切替（`S` → `E` → `T` → 電源マーク） | メニューへ戻る | ― |
| **↑ / ↓** | 実行モード切替（`SIM` / `REAL`） | メニューへ戻る | ― |
| **中央押し** | 選択項目を実行（電源マークは赤 `?` 確認画面へ） | 同じ設定で再実行 | ― |
| **中央長押し** | ― | ― | 待機を中断してメニューへ戻る |

* シャットダウン確認画面（赤 `?` 点滅）で 5 秒以内にもう一度中央を押すと安全にシャットダウンします。他の方向を押すか 5 秒経過するとキャンセルされます。

## セットアップ手順

### 1. OS パッケージ導入と Sense HAT 有効化

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y sense-hat python3-venv git
sudo raspi-config nonint do_i2c 0
echo "dtoverlay=rpi-sense" | sudo tee -a /boot/firmware/config.txt
sudo reboot
```

### 2. リポジトリ取得と仮想環境の構築

OS 標準の `sense_hat` を参照するため `--system-site-packages` を付けて仮想環境を作成します。

```bash
git clone https://github.com/silkycove/qfluxcap.git ~/qfluxcap
cd ~/qfluxcap
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 3. IBM Quantum Platform（Open Plan）の認証登録

[IBM Quantum Platform](https://quantum.cloud.ibm.com/) で Open Plan インスタンスを作成し、**API key** と **CRN** を取得して以下を一度だけ実行します（シミュレータのみ使う場合は省略可）。

```bash
python -c '
from qiskit_ibm_runtime import QiskitRuntimeService
QiskitRuntimeService.save_account(
    channel="ibm_quantum_platform",
    token="YOUR_API_KEY",
    instance="YOUR_INSTANCE_CRN",
    set_as_default=True,
    overwrite=True,
)
'
chmod 600 ~/.qiskit/qiskit-ibm.json
```

### 4. 手動実行テスト

設置の向きに合わせて `--rotation`（`0` / `90` / `180` / `270`）を指定できます。

```bash
python ~/qfluxcap/qfluxcap_sensehat.py --rotation 0
```

## 自動起動とジョイスティックシャットダウンの設定

以下のコマンドは現在のログインユーザー名（`$USER`）が自動で展開されるため、書き換え不要でそのままコピー＆ペーストして実行できます（`root` ではなく通常ユーザーで実行してください）。

### 1. シャットダウン権限の付与

```bash
echo "$USER ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff" | sudo tee /etc/sudoers.d/qfluxcap-shutdown
sudo chmod 440 /etc/sudoers.d/qfluxcap-shutdown
sudo visudo -cf /etc/sudoers.d/qfluxcap-shutdown
```

※ 1 行目の出力先頭が自身のユーザー名になっていること、および 3 行目で `parsed OK` と表示されることを確認してください。

### 2. systemd サービスの登録

```bash
sed "s/YOUR_USER/$USER/g" ~/qfluxcap/systemd/qfluxcap.service.example | sudo tee /etc/systemd/system/qfluxcap.service > /dev/null
grep -E "^(User|ExecStart)=" /etc/systemd/system/qfluxcap.service
sudo systemctl daemon-reload
sudo systemctl enable --now qfluxcap.service
systemctl status qfluxcap.service --no-pager
```

※ 2 行目で `User=<自身のユーザー名>` に置換されていること、および最後のコマンドで `Active: active (running)` と表示されることを確認してください。

* リアルタイムログの確認: `journalctl -u qfluxcap -f`
* サービスの一時停止: `sudo systemctl stop qfluxcap`

## License

このリポジトリの `LICENSE` ファイルを参照してください。
