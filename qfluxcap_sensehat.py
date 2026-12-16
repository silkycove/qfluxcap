#!/usr/bin/env python3
"""
qfluxcap for Raspberry Pi Sense HAT (Standalone Menu Edition)
Controls:
  Menu:
    Left / Right : Select item (S=Superposition, E=Entanglement, T=Teleportation, Power=Shutdown)
    Up / Down    : Toggle backend (Bottom-Left Green=SIM, Bottom-Right Red/Orange=REAL)
    Middle       : Run selected item (Power opens confirm '?' screen -> Middle again to shutdown)
  Result:
    Middle       : Re-run same circuit & backend
    Any arrow    : Return to menu
  Queued (Real QPU):
    Middle hold  : Cancel wait and return to menu
"""

import argparse
import random
import signal
import subprocess
import sys
import threading
import time
from typing import Dict, List, Tuple

from sense_hat import SenseHat
from qiskit import QuantumCircuit
from qiskit.primitives import StatevectorSampler

RGB = Tuple[int, int, int]

# Y字型 3アーム × 4ステップ（外側 0 -> 中心 3）
ARMS: List[List[List[Tuple[int, int]]]] = [
    [[(0, 0)], [(1, 1)], [(2, 2)], [(3, 3)]],                                  # Arm A (左上 -> q0)
    [[(7, 0)], [(6, 1)], [(5, 2)], [(4, 3)]],                                  # Arm B (右上 -> q1)
    [[(3, 7), (4, 7)], [(3, 6), (4, 6)], [(3, 5), (4, 5)], [(3, 4), (4, 4)]],  # Arm C (下   -> q2)
]

COLOR_BIT_0: RGB = (0, 140, 255)      # 0 = シアン
COLOR_BIT_1: RGB = (255, 110, 0)      # 1 = オレンジゴールド
COLOR_SIM: RGB = (0, 210, 80)         # SIM モードバー（緑）
COLOR_REAL: RGB = (255, 55, 0)        # REAL モードバー（赤橙）
COLOR_DIM: RGB = (14, 14, 14)         # 非選択側バー

MENU_ITEMS = ["SUP", "GHZ", "TEL", "OFF"]

ICONS: Dict[str, Tuple[RGB, List[str]]] = {
    "SUP": (
        (0, 200, 255),
        [
            "..XXXX..",
            "..X.....",
            "..XXXX..",
            ".....X..",
            "..XXXX..",
        ],
    ),
    "GHZ": (
        (255, 190, 0),
        [
            "..XXXX..",
            "..X.....",
            "..XXX...",
            "..X.....",
            "..XXXX..",
        ],
    ),
    "TEL": (
        (220, 60, 255),
        [
            ".XXXXXX.",
            "...XX...",
            "...XX...",
            "...XX...",
            "...XX...",
        ],
    ),
    "OFF": (
        (255, 35, 35),
        [
            "...XX...",
            ".X.XX.X.",
            "X..XX..X",
            "X......X",
            ".X....X.",
            "..XXXX..",
        ],
    ),
    "CONFIRM": (
        (255, 40, 40),
        [
            "..XXXX..",
            ".X....X.",
            ".....X..",
            "...XX...",
            "...X....",
            "........",
            "...X....",
        ],
    ),
    "ERROR": (
        (255, 25, 25),
        [
            "........",
            ".X....X.",
            "..X..X..",
            "...XX...",
            "...XX...",
            "..X..X..",
            ".X....X.",
        ],
    ),
}

# rotation に合わせてジョイスティック入力方向を補正
DIR_ROTATION_MAP: Dict[int, Dict[str, str]] = {
    0: {"up": "up", "down": "down", "left": "left", "right": "right", "middle": "middle"},
    90: {"up": "left", "down": "right", "left": "down", "right": "up", "middle": "middle"},
    180: {"up": "down", "down": "up", "left": "right", "right": "left", "middle": "middle"},
    270: {"up": "right", "down": "left", "left": "up", "right": "down", "middle": "middle"},
}


def build_circuit(circuit_type: str) -> QuantumCircuit:
    qc = QuantumCircuit(3)
    if circuit_type == "SUP":
        # 3量子ビット 50%ずつの重ね合わせ
        qc.h(0)
        qc.h(1)
        qc.h(2)
    elif circuit_type == "GHZ":
        # 3量子ビット 量子もつれ (|000> と |111>)
        qc.h(0)
        qc.cx(0, 1)
        qc.cx(1, 2)
    elif circuit_type == "TEL":
        # 3量子ビット 量子テレポーテーション (q0=|1> を q2 へ転送)
        qc.x(0)
        qc.barrier()
        qc.h(1)
        qc.cx(1, 2)
        qc.barrier()
        qc.cx(0, 1)
        qc.h(0)
        qc.barrier()
        # 遅延測定の原理に基づくコヒーレント補正
        qc.cx(1, 2)
        qc.cz(0, 2)
    qc.measure_all()
    return qc


class QFluxCapApp:
    def __init__(self, shots: int = 1024, rotation: int = 0, low_light: bool = True):
        self.shots = shots
        self.rotation = rotation
        self.sense = SenseHat()
        self.sense.low_light = low_light
        self.sense.set_rotation(rotation)
        self.sense.clear()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._state = "MENU"
        self._menu_idx = 0
        self._use_real = False
        self._counts: Dict[str, int] = {}
        self._flash_pending = False
        self._confirm_until = 0.0
        self._error_until = 0.0
        self._job_gen = 0
        self._render_thread: threading.Thread | None = None

    @staticmethod
    def _scale(color: RGB, factor: float) -> RGB:
        return tuple(max(0, min(255, int(c * factor))) for c in color)

    def _draw_icon_grid(self, icon_key: str, show_mode_bar: bool = False, blink_dim: bool = False):
        color, rows = ICONS[icon_key]
        if blink_dim:
            color = self._scale(color, 0.25)
        grid: List[RGB] = [(0, 0, 0)] * 64
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch == "X":
                    grid[y * 8 + x] = color

        if show_mode_bar:
            left_c = COLOR_DIM if self._use_real else COLOR_SIM
            right_c = COLOR_REAL if self._use_real else COLOR_DIM
            for x in (0, 1, 2):
                grid[7 * 8 + x] = left_c
            for x in (5, 6, 7):
                grid[7 * 8 + x] = right_c

        self.sense.set_pixels(grid)

    def _render_flux_frame(self, active_step: int, colors: List[RGB], bg_dim: float = 0.08):
        grid: List[RGB] = [(0, 0, 0)] * 64
        for arm_idx, steps in enumerate(ARMS):
            base_color = colors[arm_idx]
            for step_idx, coords in enumerate(steps):
                if step_idx == active_step:
                    pixel_color = (255, 255, 255) if step_idx == 3 else base_color
                elif step_idx == (active_step - 1) % 4:
                    pixel_color = self._scale(base_color, 0.35)
                else:
                    pixel_color = self._scale(base_color, bg_dim)
                for x, y in coords:
                    grid[y * 8 + x] = pixel_color
        self.sense.set_pixels(grid)

    def _play_completion_flash(self):
        for b in (180, 255, 100):
            if self._stop_event.is_set():
                return
            self.sense.clear(b, b, b)
            self._stop_event.wait(0.08)
        self.sense.clear()
        self._stop_event.wait(0.08)

    def _sample_result_colors(self, counts: Dict[str, int]) -> List[RGB]:
        if not counts:
            return [COLOR_BIT_0] * 3
        chosen = random.choices(list(counts.keys()), weights=list(counts.values()), k=1)[0]
        bits = chosen.zfill(3)[::-1]
        return [COLOR_BIT_1 if bits[i] == "1" else COLOR_BIT_0 for i in range(3)]

    def _render_loop(self):
        step = 0
        blink = False
        result_colors = [COLOR_BIT_0] * 3

        while not self._stop_event.is_set():
            with self._lock:
                state = self._state
                item = MENU_ITEMS[self._menu_idx]
                flash = self._flash_pending
                if flash:
                    self._flash_pending = False
                counts = dict(self._counts)
                now = time.monotonic()
                if state == "CONFIRM_SHUTDOWN" and now > self._confirm_until:
                    self._state = "MENU"
                    state = "MENU"
                    print("[MENU] シャットダウン確認がタイムアウトしました。")
                elif state == "ERROR" and now > self._error_until:
                    self._state = "MENU"
                    state = "MENU"

            if flash:
                self._play_completion_flash()
                step = 0

            if state == "MENU":
                self._draw_icon_grid(item, show_mode_bar=(item != "OFF"))
                self._stop_event.wait(0.1)
            elif state == "CONFIRM_SHUTDOWN":
                blink = not blink
                self._draw_icon_grid("CONFIRM", show_mode_bar=False, blink_dim=blink)
                self._stop_event.wait(0.35)
            elif state == "ERROR":
                self._draw_icon_grid("ERROR", show_mode_bar=False)
                self._stop_event.wait(0.2)
            elif state == "QUEUED":
                self._render_flux_frame(step, [(255, 140, 0)] * 3)
                step = (step + 1) % 4
                self._stop_event.wait(0.22)
            elif state == "RUNNING":
                self._render_flux_frame(step, [(200, 40, 255)] * 3)
                step = (step + 1) % 4
                self._stop_event.wait(0.07)
            elif state == "RESULT":
                if step == 0:
                    result_colors = self._sample_result_colors(counts)
                self._render_flux_frame(step, result_colors)
                step = (step + 1) % 4
                self._stop_event.wait(0.14)
            elif state == "SHUTTING_DOWN":
                for b in (220, 140, 70, 20, 0):
                    self.sense.clear(b, 0, 0)
                    time.sleep(0.15)
                break

    def _start_quantum_job(self):
        with self._lock:
            circuit_type = MENU_ITEMS[self._menu_idx]
            use_real = self._use_real
            self._job_gen += 1
            gen = self._job_gen
            self._state = "QUEUED" if use_real else "RUNNING"

        mode_str = "REAL" if use_real else "SIM"
        print(f"[RUN] 回路={circuit_type}, モード={mode_str}, shots={self.shots}")
        t = threading.Thread(
            target=self._execute_job_worker,
            args=(circuit_type, use_real, gen),
            daemon=True,
        )
        t.start()

    def _execute_job_worker(self, circuit_type: str, use_real: bool, gen: int):
        try:
            qc = build_circuit(circuit_type)
            if not use_real:
                time.sleep(1.2)
                sampler = StatevectorSampler()
                pub_result = sampler.run([qc], shots=self.shots).result()[0]
                counts = pub_result.data.meas.get_counts()
            else:
                from qiskit.transpiler import generate_preset_pass_manager
                from qiskit_ibm_runtime import QiskitRuntimeService
                try:
                    from qiskit_ibm_runtime.executor_sampler import Sampler as IBMSampler
                except ImportError:
                    from qiskit_ibm_runtime import SamplerV2 as IBMSampler

                service = QiskitRuntimeService()
                backend = service.least_busy(operational=True, simulator=False, min_num_qubits=3)
                print(f"[REAL] 選択された実機 QPU: {backend.name}")

                pm = generate_preset_pass_manager(backend=backend, optimization_level=1)
                isa_circuit = pm.run(qc)
                sampler = IBMSampler(mode=backend)
                job = sampler.run([isa_circuit], shots=self.shots)
                print(f"[REAL] Job ID: {job.job_id()} を投入しました。")

                while not job.in_final_state():
                    if self._stop_event.is_set() or self._job_gen != gen:
                        print("[REAL] 待機を中断しました。")
                        return
                    status = str(job.status())
                    print(f"  ステータス: {status}")
                    with self._lock:
                        if self._job_gen == gen:
                            self._state = "RUNNING" if "RUNNING" in status.upper() else "QUEUED"
                    time.sleep(5)

                pub_result = job.result()[0]
                counts = pub_result.data.meas.get_counts()

            with self._lock:
                if self._job_gen != gen:
                    return
                self._counts = dict(counts)
                self._flash_pending = True
                self._state = "RESULT"

            self._print_summary(circuit_type, counts)
        except Exception as exc:
            print(f"[ERROR] 実行エラー: {exc}", file=sys.stderr)
            with self._lock:
                if self._job_gen == gen:
                    self._error_until = time.monotonic() + 3.0
                    self._state = "ERROR"

    def _print_summary(self, circuit_type: str, counts: Dict[str, int]):
        probs = [0.0, 0.0, 0.0]
        for bitstring, count in counts.items():
            bits = bitstring.zfill(3)[::-1]
            for i in range(3):
                if bits[i] == "1":
                    probs[i] += count / self.shots
        print(f"[RESULT:{circuit_type}] counts={counts}")
        print(
            "  P(1): "
            + ", ".join(f"q{i}={p * 100:.1f}%" for i, p in enumerate(probs))
        )

    def _execute_shutdown(self):
        print("[SYSTEM] Raspberry Pi をシャットダウンします...")
        with self._lock:
            self._state = "SHUTTING_DOWN"
        time.sleep(0.9)
        self._stop_event.set()
        self.sense.clear()
        try:
            subprocess.run(["sudo", "/usr/bin/systemctl", "poweroff"], check=True)
        except Exception as exc:
            print(f"[ERROR] シャットダウン失敗: {exc}", file=sys.stderr)

    def _handle_joystick(self, direction: str, action: str):
        with self._lock:
            state = self._state

        if state == "MENU" and action == "pressed":
            if direction == "left":
                with self._lock:
                    self._menu_idx = (self._menu_idx - 1) % len(MENU_ITEMS)
                    item = MENU_ITEMS[self._menu_idx]
                print(f"[MENU] 選択: {item}")
            elif direction == "right":
                with self._lock:
                    self._menu_idx = (self._menu_idx + 1) % len(MENU_ITEMS)
                    item = MENU_ITEMS[self._menu_idx]
                print(f"[MENU] 選択: {item}")
            elif direction in ("up", "down"):
                with self._lock:
                    if MENU_ITEMS[self._menu_idx] != "OFF":
                        self._use_real = not self._use_real
                        mode_str = "REAL" if self._use_real else "SIM"
                        print(f"[MENU] モード切替: {mode_str}")
            elif direction == "middle":
                with self._lock:
                    item = MENU_ITEMS[self._menu_idx]
                if item == "OFF":
                    with self._lock:
                        self._state = "CONFIRM_SHUTDOWN"
                        self._confirm_until = time.monotonic() + 5.0
                    print("[MENU] シャットダウン確認中（5秒以内にもう一度中央押しで実行）")
                else:
                    self._start_quantum_job()

        elif state == "CONFIRM_SHUTDOWN" and action == "pressed":
            if direction == "middle":
                self._execute_shutdown()
            else:
                with self._lock:
                    self._state = "MENU"
                print("[MENU] シャットダウンをキャンセルしました。")

        elif state == "RESULT" and action == "pressed":
            if direction == "middle":
                self._start_quantum_job()
            else:
                with self._lock:
                    self._state = "MENU"
                print("[MENU] メニューに戻りました。")

        elif state == "QUEUED" and direction == "middle" and action == "held":
            with self._lock:
                self._job_gen += 1
                self._state = "MENU"
            print("[MENU] 待機をキャンセルしてメニューに戻りました。")

    def run(self):
        # 起動完了の合図として短くフラッシュ
        self.sense.clear(0, 120, 200)
        time.sleep(0.3)
        self.sense.clear()

        self._render_thread = threading.Thread(target=self._render_loop, daemon=True)
        self._render_thread.start()
        print("[START] qfluxcap スタンドアロンモードを起動しました。")

        dir_map = DIR_ROTATION_MAP[self.rotation]
        try:
            while not self._stop_event.is_set():
                for event in self.sense.stick.get_events():
                    mapped_dir = dir_map.get(event.direction, event.direction)
                    self._handle_joystick(mapped_dir, event.action)
                time.sleep(0.05)
        finally:
            self.stop()

    def stop(self):
        self._stop_event.set()
        if self._render_thread and self._render_thread.is_alive():
            self._render_thread.join(timeout=1.5)
        self.sense.clear()


def main():
    parser = argparse.ArgumentParser(description="Flux Capacitor Standalone Menu for Sense HAT")
    parser.add_argument("--shots", type=int, default=1024, help="ショット数 (既定: 1024)")
    parser.add_argument("--rotation", type=int, choices=[0, 90, 180, 270], default=0, help="LEDの回転角度")
    args = parser.parse_args()

    app = QFluxCapApp(shots=args.shots, rotation=args.rotation, low_light=True)

    def _on_signal(signum, frame):
        print(f"\n[STOP] シグナル ({signum}) を受信しました。終了します。")
        app.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    app.run()


if __name__ == "__main__":
    main()
