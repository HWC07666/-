"""Billiards physics for desktop icons, in desktop pixels.

The table is laid out inside the monitor work area, the white cue ball starts on
the left and the desktop icons are racked on the right. The caller aims with
:meth:`aim_at` and strikes with :meth:`shoot`; :meth:`step` advances the whole
simulation, including pocket exits and the ball-in-hand state after a scratch.
"""
import math
from collections import defaultdict
from dataclasses import dataclass

from .body import Body
from .eight_ball import (
    ALL_MODES,
    MODE_8BALL_AI,
    MODE_8BALL_LAN,
    MODE_8BALL_PVP,
    MODE_CLASSIC,
    EightBallRules,
    ball_group,
    choose_ai_ball_in_hand,
    plan_ai_shot,
    standard_rack_numbers,
)

# How long a sinking icon keeps its exit animation.
EXIT_SECONDS = .62
MIN_SHOT_CHARGE = 0.
RAIL_REBOUND = .88
BALL_IMPULSE = .96
ROLLING_DRAG = .45
STOP_SPEED = .008
FOLLOW_DURATION = .14
AI_PLACE_DELAY = .55
AI_AIM_SECONDS = .65
AI_CHARGE_SECONDS = .55

# Canonical power-of-two virtual physics table for LAN/Online 8-ball so Host & Guest
# execute bit-for-bit identical IEEE-754 physics regardless of monitor resolution or DPI.
CANON_W = 2048.0
CANON_H = 1024.0
CANON_RADIUS = 56.0          # 56 / 1024 = 0.0546875 (exact binary fraction)
CANON_WHITE_RADIUS = 32.0    # 32 / 1024 = 0.03125   (exact power of 2)
CANON_POCKET_RADIUS = 48.0   # 48 / 1024 = 0.046875  (exact binary fraction)
CANON_POCKETS = (
    (0.0, 0.0), (CANON_W * 0.5, 0.0), (CANON_W, 0.0),
    (0.0, CANON_H), (CANON_W * 0.5, CANON_H), (CANON_W, CANON_H),
)
CANON_FIXED_DT = 1.0 / 60.0
CANON_STROKE_TICKS = 5       # 5 * (1/60) = 0.0833s exact deterministic cue stroke


def clamp_spin(sx: float, sy: float) -> tuple[float, float]:
    """Clamp cue hit-point ``(sx, sy)`` into the playable cue-ball disk (radius 0.85)."""
    mag = math.hypot(sx, sy)
    limit = 0.85
    if mag > limit:
        scale = limit / mag
        return sx * scale, sy * scale
    if mag < 0.06:
        return 0.0, 0.0
    return float(sx), float(sy)


def spin_label(sx: float, sy: float) -> str:
    """Short Chinese label describing the current English / follow / draw setting."""
    if abs(sx) < 0.12 and abs(sy) < 0.12:
        return '中杆'
    parts = []
    if sy >= 0.18:
        parts.append('高杆')
    elif sy <= -0.18:
        parts.append('低杆')
    if sx <= -0.18:
        parts.append('左塞')
    elif sx >= 0.18:
        parts.append('右塞')
    return '+'.join(parts) if parts else '微调'


def step_spin(sx: float, sy: float, dx: int, dy: int, step: float = 0.42) -> tuple[float, float]:
    """Adjust cue hit-point by one keyboard step (``dx``, ``dy`` in {-1, 0, 1}).

    Example from center (0, 0): Up -> (0, 0.42) '高杆'; then Left -> (-0.42, 0.42) '高杆+左塞'.
    Snaps near-zero axes cleanly back to 0.0 when stepping back toward center.
    """
    nx = float(sx) + int(dx) * step
    ny = float(sy) + int(dy) * step
    if dx != 0 and abs(nx) < step * 0.35:
        nx = 0.0
    if dy != 0 and abs(ny) < step * 0.35:
        ny = 0.0
    return clamp_spin(nx, ny)


@dataclass(frozen=True)
class RoundSnapshot:
    """Value-only state, captured by the animation thread after a complete update."""

    round_serial: int
    state: str
    icon_count: int
    pocketed_icons: int
    play_ms: int
    shots: int
    first_shot_at: float | None
    mode: str = MODE_CLASSIC
    current_player: int = 0
    player_name: str = ''
    p1_group: str | None = None
    p2_group: str | None = None
    solids_left: int = 0
    stripes_left: int = 0
    eight_alive: bool = False
    winner: int | None = None
    win_reason: str = ''
    notice: str = ''
    ai_turn: bool = False
    foul: bool = False
    spin: tuple[float, float] = (0.0, 0.0)
    local_player: int | None = None
    lan_role: str = ''
    lan_connected: bool = False
    lan_match_started: bool = True
    lan_member_count: int = 1
    lan_spectator_count: int = 0
    guide_allowed: bool = True
    player_names: tuple[str, str] = ('玩家1', '玩家2')

    @property
    def round_seconds(self):
        return self.play_ms // 1000


class BilliardsMotion:
    """Positions and physics of the white ball and the desktop icon rack."""

    def __init__(self, work_area, sizes, mode=MODE_CLASSIC, player_names=None):
        self.sizes = sizes
        self.mode = mode
        self.custom_player_names = list(player_names) if player_names else None
        # The game is always drawn directly on the desktop and always manual.
        self.desktop = True
        self.manual = True
        self.work_area = work_area
        left, top, right, bottom = work_area
        width = right - left
        height = bottom - top
        # Fit a 2:1 playing surface inside the work area, including portrait and
        # ultrawide displays. Leave generous top/bottom margins so the compact
        # top toolbar never overlaps the upper pockets.
        table_height = max(1, math.floor(min(width * .86 / 2, height * .76)))
        table_width = table_height * 2
        x = round(left + (width - table_width) / 2)
        y = round(top + (height - table_height) / 2)
        self.bounds = (x, y, x + table_width, y + table_height)
        left, top, right, bottom = self.bounds
        self.width = right - left
        self.height = bottom - top
        mid = (left + right) / 2
        self.pockets = ((left, top), (mid, top), (right, top),
                        (left, bottom), (mid, bottom), (right, bottom))
        self.pocket_radius = min(49, max(18, self.height * .047))
        # Counts every (re)started round so observers can tell rounds apart.
        self.round_serial = 0
        self.snapshot_sink = None
        self.lan_role = ''  # '', 'host', 'guest'
        self.lan_connected = False
        self.lan_local_player = None
        self.lan_match_started = True
        self.lan_member_count = 1
        self.lan_spectator_count = 0
        self.guide_allowed = True
        self._guest_extrap_age = 0.0
        self._canon_state = None
        self._canon_rack = None
        self._canon_follow = [0.0, 0.0]
        self._canon_stroke_ticks = 0
        self._canon_shot_dir = (1.0, 0.0)
        self._canon_shot_speed = 0.0
        self._build_layout()
        self.last_shot_info = None
        self._host_aspect = None
        self._phys_accum = 0.0
        self._guest_sim_active = False
        self._guest_sim_shots = -1
        self._guest_sim_stopped_for = 0.0
        self._guest_settle_targets = {}
        self._remote_aim_target = None
        self._remote_charge_target = None
        self.reset()

    @property
    def is_eight_ball(self):
        return self.mode in (MODE_8BALL_AI, MODE_8BALL_PVP, MODE_8BALL_LAN)

    @property
    def local_player(self):
        if self.mode != MODE_8BALL_LAN:
            return None
        return self.lan_local_player

    def is_local_turn(self):
        if self.mode == MODE_8BALL_LAN:
            return bool(
                self.lan_connected
                and self.lan_match_started
                and self.rules is not None
                and self.lan_local_player is not None
                and self.rules.current_player == self.lan_local_player
            )
        return not self.is_ai_turn()

    def _build_layout(self):
        left, top, right, bottom = self.bounds
        total = len(self.sizes)
        active = min(15, total) if self.is_eight_ball else total
        self.active_icon_count = active
        columns = max(1, math.ceil((math.sqrt(8 * active + 1) - 1) / 2))
        if self.mode == MODE_8BALL_LAN:
            # All LAN/Online clients share exact canonical 2048x1024 ratios scaled to their 2:1 felt.
            scale = self.height / CANON_H
            self.radius = CANON_RADIUS * scale
            self.white_radius = CANON_WHITE_RADIUS * scale
            self.pocket_radius = CANON_POCKET_RADIUS * scale
            self.tile = min(64, (self.radius / .46) * .70)
            canon_pitch = CANON_RADIUS / .46
            self._canon_rack = []
            for column in range(columns):
                depth = min(column + 1, active - len(self._canon_rack))
                for i in range(depth):
                    cx = CANON_W * .52 + column * canon_pitch * .84
                    cy = CANON_H * .5 + (i - (depth - 1) / 2) * canon_pitch * .95
                    self._canon_rack.append((cx, cy))
            while len(self._canon_rack) < total:
                self._canon_rack.append((-500.0, -500.0))
            sx = self.width / CANON_W
            sy = self.height / CANON_H
            self.rack = [(left + cx * sx, top + cy * sy) for cx, cy in self._canon_rack]
            return
        self._canon_rack = None
        self.pocket_radius = min(49, max(18, self.height * .047))
        pitch = min(94, self.width * .45 / (columns + .5), self.height * .79 / columns)
        self.tile = min(64, pitch * .70)
        self.radius = pitch * .46
        self.white_radius = min(25, self.radius * .9)
        self.rack = []
        for column in range(columns):
            depth = min(column + 1, active - len(self.rack))
            for i in range(depth):
                x = left + self.width * .52 + column * pitch * .84
                y = (top + bottom) / 2 + (i - (depth - 1) / 2) * pitch * .95
                self.rack.append((x, y))
        # Inactive icons (when desktop has >15 icons in 8-ball mode) keep valid placeholder coords.
        off_x, off_y = left - 500.0, top - 500.0
        while len(self.rack) < total:
            self.rack.append((off_x, off_y))

    def set_player_names(self, p0=None, p1=None):
        if self.custom_player_names is None:
            self.custom_player_names = list(self.rules.player_names) if self.rules is not None else ['玩家1', '玩家2']
        if p0 is not None and str(p0).strip():
            self.custom_player_names[0] = str(p0).strip()[:16]
        if p1 is not None and str(p1).strip():
            self.custom_player_names[1] = str(p1).strip()[:16]
        if self.rules is not None:
            self.rules.set_player_names(self.custom_player_names[0], self.custom_player_names[1])
        if self.snapshot_sink is not None:
            self.snapshot_sink(self.snapshot())

    def set_mode(self, mode, *, lan_role='', guide_allowed=True, player_names=None, match_started=True):
        if mode not in ALL_MODES:
            raise ValueError(f'Unknown mode: {mode!r}')
        self.mode = mode
        self.lan_role = lan_role if mode == MODE_8BALL_LAN else ''
        self.lan_connected = False
        self.lan_local_player = (0 if self.lan_role == 'host' else 1 if self.lan_role == 'guest' else None)
        self.lan_match_started = bool(match_started) if mode == MODE_8BALL_LAN else True
        self.lan_member_count = 1
        self.lan_spectator_count = 0
        self.guide_allowed = bool(guide_allowed) if mode == MODE_8BALL_LAN else True
        if player_names is not None:
            self.custom_player_names = list(player_names)
        self._build_layout()
        self.last_shot_info = None
        self._host_aspect = None
        self._phys_accum = 0.0
        self._guest_sim_active = False
        self._guest_sim_shots = -1
        self._guest_sim_stopped_for = 0.0
        self._guest_settle_targets = {}
        self._remote_aim_target = None
        self._remote_charge_target = None
        self.reset()

    def _sync_screen_from_canon(self):
        """Project canonical 2048x1024 physics coordinates onto local screen pixels (never mutating canon)."""
        if self._canon_state is None:
            return
        left, top, _, _ = self.bounds
        sx = self.width / CANON_W
        sy = self.height / CANON_H
        for body, cst in zip(self.bodies, self._canon_state):
            body.x = left + cst[0] * sx
            body.y = top + cst[1] * sy
            body.vx = cst[2] * sx
            body.vy = cst[3] * sy

    def _sync_canon_from_screen_if_dirty(self):
        """If external caller/test poked screen coords directly, pull them into canonical state."""
        if self._canon_state is None:
            return
        left, top, _, _ = self.bounds
        sx = self.width / CANON_W
        sy = self.height / CANON_H
        inv_sx = CANON_W / max(1.0, float(self.width))
        inv_sy = CANON_H / max(1.0, float(self.height))
        for body, cst in zip(self.bodies, self._canon_state):
            px = left + cst[0] * sx
            py = top + cst[1] * sy
            if abs(body.x - px) > 1e-3 or abs(body.y - py) > 1e-3:
                cst[0] = (body.x - left) * inv_sx
                cst[1] = (body.y - top) * inv_sy
                cst[2] = body.vx * inv_sx
                cst[3] = body.vy * inv_sy

    def _step_canon_fixed_tick(self) -> bool:
        """Advance exactly one 1/60s tick in canonical 2048x1024 space. Returns True when balls stop."""
        if self._canon_state is None:
            return True
        if self.state == 'stroke':
            self._canon_stroke_ticks += 1
            self.stroke = self._canon_stroke_ticks * CANON_FIXED_DT
            if self._canon_stroke_ticks >= CANON_STROKE_TICKS:
                dx, dy = self._canon_shot_dir
                self._canon_state[0][2] = dx * self._canon_shot_speed
                self._canon_state[0][3] = dy * self._canon_shot_speed
                self.state = 'rolling'
            self._sync_screen_from_canon()
            return False

        left, top, _, _ = self.bounds
        orig_bounds = self.bounds
        orig_w = self.width
        orig_h = self.height
        orig_pockets = self.pockets
        orig_r = self.radius
        orig_wr = self.white_radius
        orig_pr = self.pocket_radius
        sx = orig_w / CANON_W
        sy = orig_h / CANON_H
        stopped = False
        try:
            self.bounds = (0.0, 0.0, CANON_W, CANON_H)
            self.width = CANON_W
            self.height = CANON_H
            self.pockets = CANON_POCKETS
            self.radius = CANON_RADIUS
            self.white_radius = CANON_WHITE_RADIUS
            self.pocket_radius = CANON_POCKET_RADIUS
            for idx, (body, cst) in enumerate(zip(self.bodies, self._canon_state)):
                body.x = cst[0]
                body.y = cst[1]
                body.vx = cst[2]
                body.vy = cst[3]
                body.radius = CANON_WHITE_RADIUS if idx == 0 else CANON_RADIUS
            self.cue_follow_vx, self.cue_follow_vy = self._canon_follow[0], self._canon_follow[1]

            prev_exits = set(self.exits.keys())
            self._step_ball_physics(CANON_FIXED_DT)

            for idx, (body, cst) in enumerate(zip(self.bodies, self._canon_state)):
                cst[0] = body.x
                cst[1] = body.y
                cst[2] = body.vx
                cst[3] = body.vy
            self._canon_follow[0] = self.cue_follow_vx
            self._canon_follow[1] = self.cue_follow_vy

            for idx in set(self.exits.keys()) - prev_exits:
                ex, ey, etx, ety, age = self.exits[idx]
                self.exits[idx] = (left + ex * sx, top + ey * sy, left + etx * sx, top + ety * sy, age)

            max_spd = max(
                (math.hypot(self._canon_state[idx][2], self._canon_state[idx][3])
                 for idx in range(len(self.bodies)) if idx not in self.sunk),
                default=0.0,
            )
            stopped = (self.cue_follow_timer <= 0 and max_spd < CANON_H * STOP_SPEED)
            if stopped:
                for cst in self._canon_state:
                    cst[2] = 0.0
                    cst[3] = 0.0
                self._canon_follow[0] = self._canon_follow[1] = 0.0
                for body in self.bodies:
                    body.vx = body.vy = body.impact = body.angle = 0.0
                self.cue_spin_x = self.cue_spin_y = 0.0
                self.cue_follow_vx = self.cue_follow_vy = self.cue_follow_timer = 0.0
                self.charge = 0.0
        finally:
            self.bounds = orig_bounds
            self.width = orig_w
            self.height = orig_h
            self.pockets = orig_pockets
            self.radius = orig_r
            self.white_radius = orig_wr
            self.pocket_radius = orig_pr
            self.white.radius = orig_wr
            for icon_body in self.icons:
                icon_body.radius = orig_r
            self._sync_screen_from_canon()
        return stopped

    def reset(self):
        left, top, _, bottom = self.bounds
        self.white = Body(left + self.width * .20, (top + bottom) / 2, self.white_radius, self.bounds)
        self.icons = [Body(x, y, self.radius, self.bounds) for x, y in self.rack]
        self.bodies = [self.white, *self.icons]
        self.sunk = set()
        self.inactive_indices = set()
        self.ball_numbers = [0] * len(self.icons)
        self.body_numbers = {}
        if self.is_eight_ball:
            self.rules = EightBallRules(self.mode, player_names=self.custom_player_names)
            rack_nums = standard_rack_numbers()
            for idx in range(len(self.icons)):
                if idx < self.active_icon_count:
                    num = rack_nums[idx]
                    self.ball_numbers[idx] = num
                    self.body_numbers[id(self.icons[idx])] = num
                else:
                    self.sunk.add(idx + 1)
                    self.inactive_indices.add(idx + 1)
        else:
            self.rules = None
        self.white_sunk = False
        self.exits = {}
        self.state = 'ready'
        self.ready_for = 0.
        # The timed round runs from the first shot to the last icon sinking.
        self.round_serial += 1
        self.first_shot_at = None
        self.finished_at = None
        self.paused_at = None
        self.shots = 0
        self.clock = 0.
        self.stroke = 0.
        self.power = 0.
        self.charge = 0.
        self.spin = (0.0, 0.0)
        self.cue_spin_x = 0.0
        self.cue_spin_y = 0.0
        self.cue_strike_dir = (1.0, 0.0)
        self.cue_follow_vx = 0.0
        self.cue_follow_vy = 0.0
        self.cue_follow_timer = 0.0
        self.cue_spin_hit_applied = False
        self.break_shot = True
        self.shot_was_break = False
        self.shot_first_hit = None
        self.shot_pocketed = []
        self.shot_alive_before = set()
        self._ai_plan = None
        self._ai_aim_start = None
        if self.mode == MODE_8BALL_LAN and self._canon_rack is not None:
            self._canon_state = [
                [CANON_W * .20, CANON_H * .5, 0.0, 0.0],
                *([cx, cy, 0.0, 0.0] for cx, cy in self._canon_rack),
            ]
            self._canon_follow = [0.0, 0.0]
            self._canon_stroke_ticks = 0
            self._canon_shot_dir = (1.0, 0.0)
            self._canon_shot_speed = 0.0
            self._sync_screen_from_canon()
        else:
            self._canon_state = None
        self.aim = self._aim()
        self.poses = self._poses()
        if self.snapshot_sink is not None:
            self.snapshot_sink(self.snapshot())

    def set_spin(self, sx: float, sy: float):
        self.spin = clamp_spin(sx, sy)
        if self.snapshot_sink is not None:
            self.snapshot_sink(self.snapshot())

    def reset_spin(self):
        if self.spin != (0.0, 0.0):
            self.spin = (0.0, 0.0)
            if self.snapshot_sink is not None:
                self.snapshot_sink(self.snapshot())
    @property
    def icon_count(self):
        return self.active_icon_count

    def alive_ball_numbers(self):
        if not self.is_eight_ball:
            return set()
        return {
            self.ball_numbers[index - 1]
            for index in range(1, self.active_icon_count + 1)
            if index not in self.sunk
        }

    def legal_target_indices(self, player=None):
        """Return 1-based icon indices that are legal first hits for ``player``."""
        alive_indices = [
            index for index in range(1, self.active_icon_count + 1)
            if index not in self.sunk
        ]
        if not self.is_eight_ball or self.rules is None:
            return alive_indices
        who = self.rules.current_player if player is None else player
        alive_nums = self.alive_ball_numbers()
        return [
            index for index in alive_indices
            if self.rules.is_legal_first_hit(who, self.ball_numbers[index - 1], alive_nums, is_break=self.break_shot)
        ]

    def is_ai_turn(self):
        return bool(self.is_eight_ball and self.rules is not None and self.rules.is_ai_player())

    def snapshot(self):
        """Only the owner thread may capture the live table; readers get frozen values."""
        if self.is_eight_ball and self.rules is not None:
            alive = self.alive_ball_numbers()
            solids_left = sum(1 for n in alive if ball_group(n) == 'solid')
            stripes_left = sum(1 for n in alive if ball_group(n) == 'stripe')
            eight_alive = 8 in alive
            return RoundSnapshot(
                self.round_serial, self.state, self.icon_count,
                self.pocketed_icons, self.play_ms, self.shots, self.first_shot_at,
                mode=self.mode,
                current_player=self.rules.current_player,
                player_name=self.rules.player_name(self.rules.current_player),
                p1_group=self.rules.groups[0],
                p2_group=self.rules.groups[1],
                solids_left=solids_left,
                stripes_left=stripes_left,
                eight_alive=eight_alive,
                winner=self.rules.winner,
                win_reason=self.rules.win_reason,
                notice=self.rules.notice,
                ai_turn=self.is_ai_turn(),
                foul=self.rules.foul,
                spin=self.spin,
                local_player=self.local_player,
                lan_role=self.lan_role,
                lan_connected=self.lan_connected,
                lan_match_started=self.lan_match_started,
                lan_member_count=self.lan_member_count,
                lan_spectator_count=self.lan_spectator_count,
                guide_allowed=self.guide_allowed,
                player_names=(self.rules.player_names[0], self.rules.player_names[1]),
            )
        return RoundSnapshot(self.round_serial, self.state, self.icon_count,
                             self.pocketed_icons, self.play_ms, self.shots, self.first_shot_at,
                             mode=self.mode, spin=self.spin, guide_allowed=True)

    def active_bodies(self):
        return [body for index, body in enumerate(self.bodies) if index not in self.sunk]

    @property
    def pocketed_icons(self):
        return len(self.sunk - self.inactive_indices) - (0 in self.sunk)

    @property
    def play_ms(self):
        """Whole milliseconds since the first shot; frozen once the table is cleared."""
        if self.first_shot_at is None:
            return 0
        end = self.finished_at if self.finished_at is not None else self.clock
        return max(0, round((end - self.first_shot_at) * 1000))

    @property
    def round_seconds(self):
        return self.play_ms // 1000

    def pause(self, now):
        """Freeze the round (the game is hidden). Nothing is simulated until :meth:`resume`."""
        if self.paused_at is None:
            self.paused_at = now

    def resume(self, now):
        """Continue after a pause; the hidden time does not count towards the round."""
        if self.paused_at is None:
            return
        gap = max(0., now - self.paused_at)
        if self.first_shot_at is not None and self.finished_at is None:
            self.first_shot_at += gap
        self.paused_at = None

    def _aim(self):
        x, y = self.white.x, self.white.y
        if self.is_eight_ball:
            legal = self.legal_target_indices()
            targets = [self.icons[index - 1] for index in legal]
        else:
            targets = [body for index, body in enumerate(self.icons, 1) if index not in self.sunk]
        target = min(targets, key=lambda body: (body.x - x) ** 2 + (body.y - y) ** 2, default=None)
        if target is None:
            return 1., 0.
        if self.break_shot:
            return 1., .022
        shot = self._pocket_shot(targets)
        dx, dy = (shot[0] - x, shot[1] - y) if shot else (target.x - x, target.y - y)
        distance = max(1, math.hypot(dx, dy))
        return dx / distance, dy / distance

    @staticmethod
    def _clear(x, y, tx, ty, others, radius):
        dx, dy = tx - x, ty - y
        length = dx * dx + dy * dy
        for other in others:
            t = max(0, min(1, ((other.x - x) * dx + (other.y - y) * dy) / max(1, length)))
            if math.hypot(other.x - x - t * dx, other.y - y - t * dy) < other.radius + radius:
                return False
        return True

    def _pocket_shot(self, targets):
        white = self.white
        left, top, right, bottom = self.bounds
        candidates = []
        for target in targets:
            for px, py in self.pockets:
                dx, dy = px - target.x, py - target.y
                distance = math.hypot(dx, dy)
                if distance < 1:
                    continue
                ux, uy = dx / distance, dy / distance
                contact = target.radius + white.radius
                gx, gy = target.x - ux * contact, target.y - uy * contact
                if not (left + white.radius <= gx <= right - white.radius
                        and top + white.radius <= gy <= bottom - white.radius):
                    continue
                wx, wy = gx - white.x, gy - white.y
                approach = math.hypot(wx, wy)
                alignment = (wx * ux + wy * uy) / max(1, approach)
                if alignment > .53:
                    candidates.append(((approach + distance) / alignment, target, px, py, gx, gy))
        for _, target, px, py, gx, gy in sorted(candidates, key=lambda shot: shot[0]):
            others = [body for body in targets if body is not target]
            if (self._clear(white.x, white.y, gx, gy, others, white.radius)
                    and self._clear(target.x, target.y, px, py, others, target.radius)):
                return gx, gy
        return None

    def aim_at(self, x, y):
        if self.state != 'ready':
            return
        dx, dy = x - self.white.x, y - self.white.y
        length = math.hypot(dx, dy)
        if length > 2:
            self.aim = (dx / length, dy / length)

    def shoot(self, power, now=None, spin=None):
        """Strike the white ball. ``now`` is the frame clock; the first shot starts the round timer."""
        if self.state != 'ready':
            return False
        sx, sy = clamp_spin(*spin) if spin is not None else self.spin
        power_norm = max(0.0, min(1.0, float(power)))
        al = math.hypot(self.aim[0], self.aim[1]) or 1.0
        dx, dy = float(self.aim[0]) / al, float(self.aim[1]) / al
        self.aim = (dx, dy)
        if self._canon_state is not None:
            self._sync_canon_from_screen_if_dirty()
            self._canon_stroke_ticks = 0
            self._canon_shot_dir = (dx, dy)
            self._canon_shot_speed = CANON_H * (.12 + 3.05 * power_norm) * 1.58
            self._canon_follow = [0.0, 0.0]
        self.shot_was_break = self.break_shot
        self.shot_first_hit = None
        self.shot_pocketed = []
        self.shot_alive_before = self.alive_ball_numbers()
        self._ai_plan = None
        self._ai_aim_start = None
        self.state = 'stroke'
        self.stroke = 0.
        self._phys_accum = 0.0
        self.power = self._shot_speed(power_norm)
        self.cue_spin_x = sx * (0.35 + 0.65 * power_norm)
        self.cue_spin_y = sy * (0.35 + 0.65 * power_norm)
        self.cue_strike_dir = (dx, dy)
        self.cue_follow_vx = 0.0
        self.cue_follow_vy = 0.0
        self.cue_follow_timer = 0.0
        self.cue_spin_hit_applied = False
        # Auto-reset cue hit-point to center after each strike so next shot starts neutral.
        self.spin = (0.0, 0.0)
        self.break_shot = False
        self.shots += 1
        self.last_shot_info = (dx, dy, power_norm, float(sx), float(sy), int(self.shots))
        if self.first_shot_at is None:
            self.first_shot_at = self.clock if now is None else now
            self.clock = max(self.clock, self.first_shot_at)
        return True

    def _shot_speed(self, power):
        return self.height * (.12 + 3.05 * max(0, min(1, power))) * 1.58

    def cue(self):
        if self.state not in ('ready', 'stroke'):
            return None
        dx, dy = self.aim
        pull = 12 + 34 * self.charge
        gap = pull * max(0, 1 - self.stroke / .082) if self.state == 'stroke' else pull
        tip = (self.white.x - dx * (self.white.radius + gap), self.white.y - dy * (self.white.radius + gap))
        length = min(440, self.height * .48)
        left, top, right, bottom = self.work_area
        for value, direction, low, high in ((tip[0], -dx, left + 5, right - 5),
                                            (tip[1], -dy, top + 5, bottom - 5)):
            if abs(direction) > 1e-6:
                edge = high if direction > 0 else low
                length = min(length, max(0, (edge - value) / direction))
        return tip, (tip[0] - dx * length, tip[1] - dy * length)

    def aim_guide(self):
        """Show the aim direction and one outgoing leg, independent of shot power."""
        return self.aim_preview()[0]

    def aim_preview(self):
        """Return ``(lines, circles)``: the predicted paths and the collision circles to show faintly.

        Collisions use circles of ``self.radius``, a little larger than the drawn icon, so the
        ``ghost`` circle (the white ball at the moment of contact) and the ``target`` circle make
        the real contact point visible.
        """
        if self.state != 'ready':
            return (), ()
        # On a Guest whose desktop aspect differs from Host, compute aim preview in Host's congruent space
        # and map points back to Guest's screen so cut-shot guide lines match Host physics 1:1!
        left, top, _, _ = self.bounds
        orig_w = float(self.width)
        h = float(self.height)
        guest_aspect = orig_w / max(1.0, h)
        host_aspect = float(self._host_aspect) if (self.lan_role == 'guest' and self._host_aspect) else guest_aspect
        if abs(host_aspect - guest_aspect) >= 1e-4:
            host_w = h * host_aspect
            sx = host_w / max(1.0, orig_w)
            inv_sx = 1.0 / sx
            orig_bounds = self.bounds
            orig_pockets = self.pockets
            orig_aim = self.aim
            try:
                self.bounds = (0.0, 0.0, host_w, h)
                self.width = host_w
                self.pockets = [
                    (0.0, 0.0), (host_w / 2.0, 0.0), (host_w, 0.0),
                    (0.0, h), (host_w / 2.0, h), (host_w, h),
                ]
                self.aim = self.screen_aim_to_host_aim(*orig_aim)
                for body in self.bodies:
                    body.x = (body.x - left) * sx
                    body.y = body.y - top
                raw_lines, raw_circles = self._aim_preview_raw()
                lines = tuple(
                    (role, (left + p0[0] * inv_sx, top + p0[1]), (left + p1[0] * inv_sx, top + p1[1]))
                    for role, p0, p1 in raw_lines
                )
                circles = tuple(
                    (role, (left + pt[0] * inv_sx, top + pt[1]), rad)
                    for role, pt, rad in raw_circles
                )
                return lines, circles
            finally:
                for body in self.bodies:
                    body.x = left + body.x * inv_sx
                    body.y = top + body.y
                self.bounds = orig_bounds
                self.width = orig_w
                self.pockets = orig_pockets
                self.aim = orig_aim
        return self._aim_preview_raw()

    def _aim_preview_raw(self):
        x, y, radius = self.white.x, self.white.y, self.white.radius
        dx, dy = self.aim
        targets = [body for index, body in enumerate(self.icons, 1) if index not in self.sunk]
        origin = x, y
        hit, kind, contact, velocity = self._guide_leg(origin, (dx, dy), radius, targets)
        lines = []
        gap = radius + 5
        if math.dist(origin, hit) > gap:
            lines.append(('incoming', (x + dx * gap, y + dy * gap), hit))
        vx, vy = velocity
        outgoing = []
        circles = []
        sx, sy = self.spin
        if kind == 'rail':
            hit_x, hit_y = contact
            rvx = -vx * RAIL_REBOUND if hit_x else vx
            rvy = -vy * RAIL_REBOUND if hit_y else vy
            if abs(sx) > 0.04:
                if hit_x:
                    nx_r = -1.0 if vx > 0 else 1.0
                    # Right English tangent t = (ny, -nx) = (0, -nx_r)
                    rvy += (-nx_r) * sx * abs(vx) * 0.72
                if hit_y:
                    ny_r = -1.0 if vy > 0 else 1.0
                    # Right English tangent t = (ny, -nx) = (ny_r, 0)
                    rvx += ny_r * sx * abs(vy) * 0.72
            outgoing.append(('white', hit, (rvx, rvy), radius, targets))
            circles.append(('ghost', hit, radius))
        elif kind == 'ball':
            target = contact
            target_pos = target.x, target.y
            separation = math.dist(hit, target_pos)
            legal_hit = True
            if self.is_eight_ball and self.rules is not None:
                num = self.body_numbers.get(id(target))
                if num:
                    legal_hit = self.rules.is_legal_first_hit(
                        self.rules.current_player, num, self.alive_ball_numbers(), is_break=self.break_shot)
            circles.append(('ghost', hit, radius))
            circles.append(('target' if legal_hit else 'illegal_target', target_pos, target.radius))
            if separation > 1e-6:
                nx, ny = (target.x - hit[0]) / separation, (target.y - hit[1]) / separation
                impulse = (vx * nx + vy * ny) * BALL_IMPULSE
                pushed = impulse * nx, impulse * ny
                other_targets = [body for body in targets if body is not target]
                wvx, wvy = vx - pushed[0], vy - pushed[1]
                if abs(sy) > 0.04:
                    factor = 0.58 if sy > 0 else 0.72
                    boost = sy * abs(impulse) * factor
                    wvx += dx * boost
                    wvy += dy * boost
                outgoing.append(('white', hit, (wvx, wvy), radius, other_targets))
                outgoing.append(('target' if legal_hit else 'illegal', target_pos, pushed, target.radius, other_targets))
        for role, start, motion, size, obstacles in outgoing:
            end, _, _, _ = self._guide_leg(start, motion, size, obstacles)
            if math.dist(start, end) >= 2:
                lines.append((role, start, end))
        return tuple(lines), tuple(circles)

    def _guide_leg(self, origin, velocity, radius, obstacles):
        """Trace a direction to the next geometric contact; do not predict stopping."""
        x, y = origin
        speed = math.hypot(*velocity)
        if speed <= 1e-9:
            return origin, 'stop', None, (0., 0.)
        dx, dy = velocity[0] / speed, velocity[1] / speed
        distance, kind, contact = self._boundary_event(origin, (dx, dy), radius)
        for body in obstacles:
            entry = self._ray_circle(x, y, dx, dy, body.x, body.y, radius + body.radius)
            if entry is not None and entry < distance:
                distance, kind, contact = entry, 'ball', body
        return (x + dx * distance, y + dy * distance), kind, contact, velocity

    def _boundary_event(self, origin, direction, radius):
        """First rail or pocket contact, shared by the guide and moving balls.

        At corner mouths the rail is open: a path crossing the actual table edge
        inside the visible hole may continue past the inset ball-centre boundary.
        """
        x, y = origin
        dx, dy = direction
        left, top, right, bottom = self.bounds
        rail_x = ((right - radius if dx > 0 else left + radius) - x) / dx if abs(dx) > 1e-6 else math.inf
        rail_y = ((bottom - radius if dy > 0 else top + radius) - y) / dy if abs(dy) > 1e-6 else math.inf
        rail = max(0., min(rail_x, rail_y))
        contact = (rail_x <= rail + 1e-6, rail_y <= rail + 1e-6)
        distance, kind = rail, 'rail'
        edge_x = ((right if dx > 0 else left) - x) / dx if abs(dx) > 1e-6 else math.inf
        edge_y = ((bottom if dy > 0 else top) - y) / dy if abs(dy) > 1e-6 else math.inf
        edge = min(edge_x, edge_y)
        for px, py in self.pockets:
            entry = self._ray_circle(x, y, dx, dy, px, py, self.pocket_radius + radius * .55)
            if entry is None:
                continue
            corner_mouth = (px in (left, right) and math.isfinite(edge) and edge >= 0
                            and (x + dx * edge - px) ** 2 + (y + dy * edge - py) ** 2
                            <= self.pocket_radius ** 2)
            if entry <= distance or (kind == 'rail' and corner_mouth):
                distance, kind, contact = entry, 'pocket', (px, py)
        return distance, kind, contact

    @staticmethod
    def _ray_circle(x, y, dx, dy, cx, cy, radius):
        offset_x, offset_y = cx - x, cy - y
        forward = offset_x * dx + offset_y * dy
        across = offset_x * dy - offset_y * dx
        clearance = radius ** 2 - across ** 2
        if forward > 0 and clearance > 0:
            return max(0., forward - math.sqrt(clearance))
        return None

    def step(self, dt, now):
        """Advance the simulation with the runner's monotonic frame clock."""
        dt = max(0, min(.05, dt))
        if self.exits:
            self.exits = {i: (x, y, tx, ty, age + dt) for i, (x, y, tx, ty, age) in self.exits.items()
                          if age + dt < EXIT_SECONDS}
        if self.state == 'finished':
            return
        self.clock = now
        if self.state == 'return_white':
            self.ready_for += dt
            if self.ready_for >= (.45 if self.is_eight_ball else .8):
                self.state = 'ball_in_hand'
                self.ready_for = 0.
                if not self.is_eight_ball:
                    self._auto_place()
            return
        if self.state == 'ball_in_hand':
            if self.is_ai_turn():
                self.ready_for += dt
                if self.ready_for >= AI_PLACE_DELAY:
                    alive = [i for i in range(1, self.active_icon_count + 1) if i not in self.sunk]
                    legal = self.legal_target_indices()
                    px, py = choose_ai_ball_in_hand(self, legal, alive)
                    if not self.place_white(px, py):
                        self._auto_place()
            return
        if self.state == 'ready':
            self.ready_for += dt
            if self.is_ai_turn():
                self._step_ai_turn(now)
            return
        if self.mode == MODE_8BALL_LAN and self._canon_state is not None:
            # Canonical 2048x1024 fixed-1/60s simulation: bit-for-bit identical between Host & Guest!
            self._phys_accum += dt
            stopped = False
            while self._phys_accum >= CANON_FIXED_DT:
                self._phys_accum -= CANON_FIXED_DT
                if self._step_canon_fixed_tick():
                    stopped = True
                    break
            if stopped:
                self.ready_for = 0.
                if self.is_eight_ball and self.rules is not None:
                    self._finish_eight_ball_shot(now)
                elif self.white_sunk:
                    self.state = 'return_white'
                else:
                    self.state = 'ready'
                    self.aim = self._aim()
            self.poses = self._poses()
            return
        if self.state == 'stroke':
            self.stroke += dt
            if self.stroke < .082:
                return
            self.white.vx = self.aim[0] * self.power
            self.white.vy = self.aim[1] * self.power
            self.state = 'rolling'
            self._phys_accum = self.stroke - .082
        else:
            self._phys_accum += dt
        step_dt = self._phys_accum
        self._phys_accum = 0.0
        self._step_ball_physics(step_dt)
        cleared = (not self.is_eight_ball) and (self.pocketed_icons == self.active_icon_count)
        stopped = (self.cue_follow_timer <= 0
                   and max((math.hypot(body.vx, body.vy) for body in self.active_bodies()), default=0) < self.height * STOP_SPEED)
        if cleared or stopped:
            for body in self.bodies:
                body.vx = body.vy = body.impact = body.angle = 0.
            self.cue_spin_x = self.cue_spin_y = 0.0
            self.cue_follow_vx = self.cue_follow_vy = self.cue_follow_timer = 0.0
            self.charge = 0.
            self.ready_for = 0.
            if self.is_eight_ball and self.rules is not None:
                self._finish_eight_ball_shot(now)
            elif cleared:
                self.state = 'finished'
                self.finished_at = now
            elif self.white_sunk:
                self.state = 'return_white'
            else:
                self.state = 'ready'
                self.aim = self._aim()
        self.poses = self._poses()

    def _step_ai_turn(self, now):
        if self._ai_plan is None:
            alive = [i for i in range(1, self.active_icon_count + 1) if i not in self.sunk]
            legal = self.legal_target_indices()
            self._ai_plan = plan_ai_shot(self, legal, alive, is_break=self.break_shot)
            self._ai_aim_start = self.aim
        target_aim, target_power = self._ai_plan
        t = self.ready_for
        if t < AI_AIM_SECONDS:
            frac = min(1., t / max(.01, AI_AIM_SECONDS))
            ease = frac * frac * (3 - 2 * frac)
            a0 = math.atan2(self._ai_aim_start[1], self._ai_aim_start[0])
            a1 = math.atan2(target_aim[1], target_aim[0])
            delta = (a1 - a0 + math.pi) % math.tau - math.pi
            angle = a0 + delta * ease
            self.aim = (math.cos(angle), math.sin(angle))
            self.charge = 0.
        elif t < AI_AIM_SECONDS + AI_CHARGE_SECONDS:
            self.aim = target_aim
            frac = min(1., (t - AI_AIM_SECONDS) / max(.01, AI_CHARGE_SECONDS))
            self.charge = target_power * frac
        else:
            self.aim = target_aim
            self.charge = target_power
            self.shoot(target_power, now)

    def _spot_eight_ball(self):
        """Return the 8-ball to the foot spot (or first clear point along the center line)."""
        eight_idx = next((i + 1 for i, n in enumerate(self.ball_numbers) if n == 8), None)
        if eight_idx is None:
            return
        body = self.icons[eight_idx - 1]
        left, top, right, bottom = self.bounds
        cy = (top + bottom) / 2
        start_x = left + self.width * .52
        step = max(2., body.radius * .5)
        others = [b for idx, b in enumerate(self.bodies) if idx not in self.sunk and idx != eight_idx]
        x = start_x
        while x <= right - body.radius - 2:
            if all(math.hypot(x - other.x, cy - other.y) >= body.radius + other.radius + 1 for other in others):
                break
            x += step
        body.x = min(right - body.radius - 2, x)
        body.y = cy
        body.vx = body.vy = body.impact = body.angle = 0.
        if self._canon_state is not None:
            self._canon_state[eight_idx] = [
                (body.x - left) * (CANON_W / max(1.0, float(self.width))),
                (body.y - top) * (CANON_H / max(1.0, float(self.height))),
                0.0, 0.0,
            ]
            self._sync_screen_from_canon()
        self.sunk.discard(eight_idx)
        self.exits.pop(eight_idx, None)

    def _finish_eight_ball_shot(self, now):
        outcome = self.rules.evaluate_shot(
            was_break=self.shot_was_break,
            first_hit=self.shot_first_hit,
            pocketed=list(self.shot_pocketed),
            scratch=self.white_sunk,
            alive_before=self.shot_alive_before,
            alive_after=self.alive_ball_numbers(),
        )
        if outcome.spot_eight:
            self._spot_eight_ball()
        if outcome.winner is not None:
            self.state = 'finished'
            self.finished_at = now
        elif outcome.ball_in_hand:
            # Foul gives the incoming player ball-in-hand anywhere on the table.
            was_scratched = self.white_sunk
            self.white_sunk = True
            self.sunk.add(0)
            self.state = 'return_white' if was_scratched else 'ball_in_hand'
        else:
            self.state = 'ready'
            self.aim = self._aim()
        if self.snapshot_sink is not None:
            self.snapshot_sink(self.snapshot())

    def _in_pocket(self, body):
        capture = self.pocket_radius + body.radius * .55
        return next(((x, y) for x, y in self.pockets
                     if (body.x - x) ** 2 + (body.y - y) ** 2 < capture * capture), None)

    def _start_exit(self, index, body, pocket):
        # The icon is drawn into the pocket centre, which always lies inside the work area.
        px, py = pocket
        self.exits[index] = (body.x, body.y, px, py, 0.)

    def exit_visual(self, index):
        """Return ``(x, y, fade, scale, spin)`` for a sinking icon, or None once it is gone.

        The icon slides to the pocket centre while shrinking and turning, then fades out.
        """
        exit_state = self.exits.get(index)
        if exit_state is None:
            return None
        x, y, tx, ty, age = exit_state
        progress = min(1., age / EXIT_SECONDS)
        slide = min(1., progress / .5)
        travel = slide * slide * (3 - 2 * slide)
        fade = max(0., min(1., (progress - .40) / .60))
        shrink = max(0., min(1., (progress - .10) / .80))
        scale = 1 - .70 * shrink * shrink * (3 - 2 * shrink)
        left, _, right, _ = self.work_area
        spin = (260 if tx < (left + right) / 2 else -260) * progress ** 2
        return x + (tx - x) * travel, y + (ty - y) * travel, fade, scale, spin

    def can_place_white(self, x, y):
        left, top, right, bottom = self.bounds
        r = self.white.radius
        if not (left + r <= x <= right - r and top + r <= y <= bottom - r):
            return False
        if any(math.hypot(x - px, y - py) < self.pocket_radius + r for px, py in self.pockets):
            return False
        if any(math.hypot(x - body.x, y - body.y) < r + body.radius + 2 for body in self.active_bodies()):
            return False
        return True

    def place_white(self, x, y):
        if self.state != 'ball_in_hand':
            return False
        if not self.can_place_white(x, y):
            return False
        self.white.x = x
        self.white.y = y
        if self._canon_state is not None:
            left, top, _, _ = self.bounds
            self._canon_state[0] = [
                (x - left) * (CANON_W / max(1.0, float(self.width))),
                (y - top) * (CANON_H / max(1.0, float(self.height))),
                0.0, 0.0,
            ]
            self._sync_screen_from_canon()
        self.sunk.discard(0)
        self.white_sunk = False
        self.state = 'ready'
        self.ready_for = 0.
        self.aim = self._aim()
        if self.snapshot_sink is not None:
            self.snapshot_sink(self.snapshot())
        return True

    def _auto_place(self):
        left, top, _, _ = self.bounds
        for fx in (.20, .31, .42, .54, .66, .78):
            for fy in (.5, .31, .69, .19, .81):
                if self.place_white(left + self.width * fx, top + self.height * fy):
                    return True
        return False

    def _walls(self, body):
        speed = math.hypot(body.vx, body.vy)
        if speed:
            _, kind, _ = self._boundary_event(
                (body.x, body.y), (body.vx / speed, body.vy / speed), body.radius)
            if kind == 'pocket':
                return
        left, top, right, bottom = self.bounds
        for axis, velocity, low, high in (('x', 'vx', left + body.radius, right - body.radius),
                                          ('y', 'vy', top + body.radius, bottom - body.radius)):
            position = getattr(body, axis)
            speed = getattr(body, velocity)
            if position < low or position > high:
                setattr(body, axis, max(low, min(high, position)))
                if (position < low and speed < 0) or (position > high and speed > 0):
                    setattr(body, velocity, -speed * RAIL_REBOUND)
                    body.impact = max(body.impact, min(.23, abs(speed) / self.height * .25))
                    if body is self.white and abs(self.cue_spin_x) > 0.03:
                        # Inward rail normal (nx, ny); right-English tangent in screen coords is (ny, -nx).
                        if axis == 'x':
                            nx_r = 1.0 if position < low else -1.0
                            body.vy += (-nx_r) * self.cue_spin_x * abs(speed) * 0.72
                        else:
                            ny_r = 1.0 if position < low else -1.0
                            body.vx += ny_r * self.cue_spin_x * abs(speed) * 0.72
                        self.cue_spin_x *= 0.45

    def _collisions(self, bodies, dt=0., motion=None):
        # Nearby buckets keep the number of tested pairs low on crowded desktops.
        cell = max(1, self.radius * 2)
        buckets = defaultdict(list)
        for body in bodies:
            gx = math.floor(body.x / cell)
            gy = math.floor(body.y / cell)
            for y in range(gy - 1, gy + 2):
                for x in range(gx - 1, gx + 2):
                    for other in buckets.get((x, y), ()):
                        # Rewind only an uninterrupted straight leg. A wall or a previous
                        # collision in this substep invalidates that trajectory.
                        straight = motion is not None and all(
                            motion.get(id(ball)) == (ball.x, ball.y, ball.vx, ball.vy)
                            for ball in (other, body))
                        self._collide(other, body, dt if straight else 0.)
            buckets[gx, gy].append(body)

    def _collide(self, a, b, dt=0.):
        dx = b.x - a.x
        dy = b.y - a.y
        limit = a.radius + b.radius
        # Resolve at first contact, not at the overlapping frame endpoint. The latter
        # rotates the normal on thin cuts and disagrees with the aim guide.
        contact_normal = None
        rvx, rvy = b.vx - a.vx, b.vy - a.vy
        speed = math.hypot(rvx, rvy)
        if dt > 0 and speed > 1e-6:
            sx, sy = dx - rvx * dt, dy - rvy * dt
            if sx * sx + sy * sy >= limit * limit:
                entry = self._ray_circle(0., 0., -rvx / speed, -rvy / speed, sx, sy, limit)
                if entry is not None and entry <= speed * dt:
                    hit_time = entry / speed
                    contact_normal = ((sx + rvx * hit_time) / limit, (sy + rvy * hit_time) / limit)
        if contact_normal is None and dx * dx + dy * dy >= limit * limit:
            return
        distance = math.hypot(dx, dy)
        nx, ny = (dx / distance, dy / distance) if distance > 1e-6 else (1., 0.)
        # Keep overlap correction at the current positions so a chain collision does
        # not rewind a ball through another contact already resolved this substep.
        correction = max(0., limit - distance) * .5
        a.x -= nx * correction
        a.y -= ny * correction
        b.x += nx * correction
        b.y += ny * correction
        if contact_normal is not None:
            nx, ny = contact_normal
        closing = (b.vx - a.vx) * nx + (b.vy - a.vy) * ny
        if closing >= 0:
            return
        if self.is_eight_ball and self.shot_first_hit is None:
            if a is self.white:
                self.shot_first_hit = self.body_numbers.get(id(b))
            elif b is self.white:
                self.shot_first_hit = self.body_numbers.get(id(a))
        impulse = -closing * BALL_IMPULSE
        pre_white_vx, pre_white_vy = self.white.vx, self.white.vy
        a.vx -= nx * impulse
        a.vy -= ny * impulse
        b.vx += nx * impulse
        b.vy += ny * impulse
        if (a is self.white or b is self.white) and not self.cue_spin_hit_applied:
            self.cue_spin_hit_applied = True
            if abs(self.cue_spin_y) > 0.04:
                pre_speed = math.hypot(pre_white_vx, pre_white_vy)
                if pre_speed > 1e-6:
                    ux, uy = pre_white_vx / pre_speed, pre_white_vy / pre_speed
                else:
                    ux, uy = self.cue_strike_dir
                factor = 0.58 if self.cue_spin_y > 0 else 0.72
                boost = self.cue_spin_y * abs(impulse) * factor
                self.cue_follow_vx = ux * boost
                self.cue_follow_vy = uy * boost
                self.cue_follow_timer = FOLLOW_DURATION
                self.cue_spin_y *= 0.25
        impact = min(.23, impulse / self.height * .30)
        a.impact = max(a.impact, impact)
        b.impact = max(b.impact, impact)
        a.angle -= ny * impact * 95
        b.angle += ny * impact * 95

    def screen_aim_to_host_aim(self, dx: float, dy: float) -> tuple[float, float]:
        """Convert Guest's screen-space aim direction into Host's aspect-ratio space so shots match 1:1."""
        guest_aspect = float(self.width) / max(1.0, float(self.height))
        host_aspect = float(self._host_aspect) if self._host_aspect else guest_aspect
        scale_x = host_aspect / max(0.1, guest_aspect)
        hx = dx * scale_x
        hy = dy
        length = math.hypot(hx, hy)
        if length <= 1e-9:
            return (1.0, 0.0)
        return (hx / length, hy / length)

    def host_aim_to_screen_aim(self, hdx: float, hdy: float) -> tuple[float, float]:
        """Convert Host's aspect-ratio aim direction into Guest's screen space for accurate visual cue."""
        guest_aspect = float(self.width) / max(1.0, float(self.height))
        host_aspect = float(self._host_aspect) if self._host_aspect else guest_aspect
        scale_x = guest_aspect / max(0.1, host_aspect)
        sx = hdx * scale_x
        sy = hdy
        length = math.hypot(sx, sy)
        if length <= 1e-9:
            return (1.0, 0.0)
        return (sx / length, sy / length)

    def start_guest_shot(self, dx: float, dy: float, power: float, spin=None, *, shots: int | None = None, is_host_space: bool = True):
        """Begin a local 60 FPS canonical physics simulation on an Online Guest from Host ``shot_start`` or 0ms prediction."""
        if self._guest_settle_targets:
            for body_idx, (tx, ty) in self._guest_settle_targets.items():
                body = self.white if body_idx == 0 else (
                    self.icons[body_idx - 1] if 1 <= body_idx <= self.active_icon_count else None
                )
                if body is not None:
                    body.x, body.y = tx, ty
            self._guest_settle_targets = {}
            self._sync_screen_from_canon()

        if is_host_space:
            hdx, hdy = float(dx), float(dy)
            hl = math.hypot(hdx, hdy) or 1.0
            hdx, hdy = hdx / hl, hdy / hl
            sdx, sdy = self.host_aim_to_screen_aim(hdx, hdy)
        else:
            sdx, sdy = float(dx), float(dy)
            sl = math.hypot(sdx, sdy) or 1.0
            sdx, sdy = sdx / sl, sdy / sl
            hdx, hdy = self.screen_aim_to_host_aim(sdx, sdy)

        self.aim = (sdx, sdy)
        self._guest_sim_host_aim = (hdx, hdy)
        power_norm = max(MIN_SHOT_CHARGE, min(1.0, float(power)))
        sx, sy = clamp_spin(spin[0], spin[1]) if (spin is not None and len(spin) == 2) else (0.0, 0.0)
        if self._canon_state is not None:
            self._sync_canon_from_screen_if_dirty()
            self._canon_stroke_ticks = 0
            self._canon_shot_dir = (hdx, hdy)
            self._canon_shot_speed = CANON_H * (.12 + 3.05 * power_norm) * 1.58
            self._canon_follow = [0.0, 0.0]
        self.charge = power_norm
        self.state = 'stroke'
        self.stroke = 0.0
        self.power = self._shot_speed(power_norm)
        self.cue_spin_x = sx * (0.35 + 0.65 * power_norm)
        self.cue_spin_y = sy * (0.35 + 0.65 * power_norm)
        self.cue_strike_dir = (hdx, hdy)
        self.cue_follow_vx = 0.0
        self.cue_follow_vy = 0.0
        self.cue_follow_timer = 0.0
        self.cue_spin_hit_applied = False
        self.spin = (0.0, 0.0)
        self.shot_pocketed = []
        self.shot_first_hit = None
        if shots is not None:
            self.shots = int(shots)
        self._guest_sim_active = True
        self._guest_sim_shots = int(self.shots)
        self._guest_sim_elapsed = 0.0
        self._guest_sim_stopped_for = 0.0
        self._phys_accum = 0.0
        self._guest_settle_targets = {}
        self._remote_aim_target = None
        self._remote_charge_target = None

    def _step_ball_physics_host_congruent(self, dt: float):
        """Run ``_step_ball_physics`` in Host's exact aspect-ratio space so cross-aspect monitors stay 100% synced."""
        left, top, right, bottom = self.bounds
        orig_w = float(self.width)
        h = float(self.height)
        guest_aspect = orig_w / max(1.0, h)
        host_aspect = float(self._host_aspect) if self._host_aspect else guest_aspect
        if abs(host_aspect - guest_aspect) < 1e-4:
            self._step_ball_physics(dt)
            return

        host_w = h * host_aspect
        scale_x = host_w / max(1.0, orig_w)
        inv_scale_x = 1.0 / scale_x

        orig_bounds = self.bounds
        orig_pockets = self.pockets
        try:
            self.bounds = (0.0, 0.0, host_w, h)
            self.width = host_w
            self.pockets = [
                (0.0, 0.0), (host_w / 2.0, 0.0), (host_w, 0.0),
                (0.0, h), (host_w / 2.0, h), (host_w, h),
            ]
            for body in self.bodies:
                body.x = (body.x - left) * scale_x
                body.y = body.y - top
                body.vx *= scale_x
            self.cue_follow_vx *= scale_x

            # Map newly created pocket exits back to Guest screen space after physics
            prev_exit_keys = set(self.exits.keys())
            self._step_ball_physics(dt)

            for idx in set(self.exits.keys()) - prev_exit_keys:
                ex, ey, etx, ety, age = self.exits[idx]
                self.exits[idx] = (left + ex * inv_scale_x, top + ey, left + etx * inv_scale_x, top + ety, age)
            for body in self.bodies:
                body.x = left + body.x * inv_scale_x
                body.y = top + body.y
                body.vx *= inv_scale_x
            self.cue_follow_vx *= inv_scale_x
        finally:
            self.bounds = orig_bounds
            self.width = orig_w
            self.pockets = orig_pockets

    def _step_ball_physics(self, dt: float):
        """Advance rolling balls, walls, collisions, spin, and pockets without rule settlement."""
        speed = max((math.hypot(body.vx, body.vy) for body in self.active_bodies()), default=0)
        steps = max(1, math.ceil(dt * max(180, speed / max(.5, self.white_radius) * 1.7)))
        h = dt / steps
        for _ in range(steps):
            motion = {}
            for index, body in enumerate(self.bodies):
                if index in self.sunk:
                    continue
                spd = math.hypot(body.vx, body.vy)
                pocket = self._in_pocket(body)
                if pocket is None and spd:
                    distance, kind, contact = self._boundary_event(
                        (body.x, body.y), (body.vx / spd, body.vy / spd), body.radius)
                    if kind == 'pocket' and distance <= spd * h:
                        pocket = contact
                body.x += body.vx * h
                body.y += body.vy * h
                if pocket is not None:
                    self.sunk.add(index)
                    if index == 0:
                        self.white_sunk = True
                    else:
                        if self.is_eight_ball:
                            num = self.ball_numbers[index - 1]
                            if num:
                                self.shot_pocketed.append(num)
                        self._start_exit(index, body, pocket)
                else:
                    before_wall = body.x, body.y, body.vx, body.vy
                    self._walls(body)
                    if before_wall == (body.x, body.y, body.vx, body.vy):
                        motion[id(body)] = before_wall
            active = self.active_bodies()
            self._collisions(active, h, motion)
            if self.cue_follow_timer > 0 and 0 not in self.sunk:
                slice_t = min(h, self.cue_follow_timer)
                frac = slice_t / FOLLOW_DURATION
                self.white.vx += self.cue_follow_vx * frac
                self.white.vy += self.cue_follow_vy * frac
                self.cue_follow_timer = max(0.0, self.cue_follow_timer - slice_t)
            self.cue_spin_x *= math.exp(-h * 0.55)
            self.cue_spin_y *= math.exp(-h * 0.75)
            for body in active:
                self._walls(body)
                spd = math.hypot(body.vx, body.vy)
                if spd:
                    drag = max(0, 1 - self.height * ROLLING_DRAG * h / spd)
                    body.vx *= drag
                    body.vy *= drag
                body.impact *= math.exp(-h * 12)
                body.angle *= math.exp(-h * 4)

    def step_guest_effects(self, dt, *, online_sim: bool = False):
        """Advance pocket exits, smooth opponent cue interpolation, and local 60 FPS online physics."""
        dt = max(0, min(.05, dt))
        if self.exits:
            self.exits = {i: (x, y, tx, ty, age + dt) for i, (x, y, tx, ty, age) in self.exits.items()
                          if age + dt < EXIT_SECONDS}

        # Smoothly interpolate remote opponent's aim cue & pull charge at 60 FPS (masks 8Hz online aim rate)
        if self.state == 'ready' and not self.is_local_turn():
            blend = 1.0 - math.exp(-dt * 18.0)
            if self._remote_aim_target is not None:
                a0 = math.atan2(self.aim[1], self.aim[0])
                a1 = math.atan2(self._remote_aim_target[1], self._remote_aim_target[0])
                delta = (a1 - a0 + math.pi) % math.tau - math.pi
                if abs(delta) < 1e-4:
                    self.aim = self._remote_aim_target
                else:
                    ang = a0 + delta * blend
                    self.aim = (math.cos(ang), math.sin(ang))
            if self._remote_charge_target is not None:
                diff = self._remote_charge_target - self.charge
                self.charge = self._remote_charge_target if abs(diff) < 1e-3 else (self.charge + diff * blend)

        # Smoothly glide any tiny post-shot settlement offset into Host's exact resting positions (zero flash/teleport!)
        if self._guest_settle_targets and self.state not in ('stroke', 'rolling'):
            glide = 1.0 - math.exp(-dt * 20.0)
            remaining_targets = {}
            for body_idx, (tx, ty) in self._guest_settle_targets.items():
                body = self.white if body_idx == 0 else (self.icons[body_idx - 1] if 1 <= body_idx <= self.active_icon_count else None)
                if body is None or body_idx in self.sunk:
                    continue
                dx = tx - body.x
                dy = ty - body.y
                if dx * dx + dy * dy <= 0.25:
                    body.x = tx
                    body.y = ty
                else:
                    body.x += dx * glide
                    body.y += dy * glide
                    remaining_targets[body_idx] = (tx, ty)
            self._guest_settle_targets = remaining_targets

        if online_sim and self._guest_sim_active:
            self._guest_sim_elapsed = getattr(self, '_guest_sim_elapsed', 0.0) + dt
            if self._canon_state is not None:
                if self._guest_sim_stopped_for > 0.0:
                    self._guest_sim_stopped_for += dt
                    # Safety release if Host's settlement packet was lost on the network
                    if self._guest_sim_stopped_for >= 3.0:
                        self._guest_sim_active = False
                else:
                    self._phys_accum += dt
                    while self._phys_accum >= CANON_FIXED_DT:
                        self._phys_accum -= CANON_FIXED_DT
                        if self._step_canon_fixed_tick():
                            self._guest_sim_stopped_for = 0.001
                            break
            else:
                fixed_dt = CANON_FIXED_DT
                if self.state == 'stroke':
                    self.stroke += dt
                    if self.stroke >= .082:
                        hdx, hdy = getattr(self, '_guest_sim_host_aim', self.aim)
                        guest_aspect = float(self.width) / max(1.0, float(self.height))
                        host_aspect = float(self._host_aspect) if self._host_aspect else guest_aspect
                        inv_sx = guest_aspect / max(0.1, host_aspect)
                        self.white.vx = (hdx * self.power) * inv_sx
                        self.white.vy = hdy * self.power
                        self.state = 'rolling'
                        self._phys_accum = self.stroke - .082
                elif self.state == 'rolling':
                    self._phys_accum += dt
                if self.state == 'rolling':
                    while self._phys_accum >= fixed_dt:
                        self._phys_accum -= fixed_dt
                        self._step_ball_physics_host_congruent(fixed_dt)
                    stopped = (
                        self.cue_follow_timer <= 0
                        and max((math.hypot(body.vx, body.vy) for body in self.active_bodies()), default=0)
                        < self.height * STOP_SPEED
                    )
                    if stopped:
                        for body in self.bodies:
                            body.vx = body.vy = body.impact = body.angle = 0.0
                        self.cue_spin_x = self.cue_spin_y = 0.0
                        self.cue_follow_vx = self.cue_follow_vy = self.cue_follow_timer = 0.0
                        self.charge = 0.0
        elif self.state == 'rolling' and self._guest_extrap_age < 0.036:
            step = min(dt, 0.036 - self._guest_extrap_age)
            self._guest_extrap_age += step
            left, top, right, bottom = self.bounds
            for index, body in enumerate(self.bodies):
                if index in self.sunk:
                    continue
                if body.vx or body.vy:
                    body.x = max(left + body.radius, min(right - body.radius, body.x + body.vx * step))
                    body.y = max(top + body.radius, min(bottom - body.radius, body.y + body.vy * step))
        self.poses = self._poses()

    def export_lan_state(self) -> dict:
        """Export exact canonical normalized table state (power-of-two exact floats for bit-identical sync)."""
        use_canon = (self._canon_state is not None)
        if use_canon:
            self._sync_canon_from_screen_if_dirty()
            balls = []
            for idx in range(self.active_icon_count):
                body = self.icons[idx]
                cst = self._canon_state[idx + 1]
                num = self.ball_numbers[idx]
                balls.append([
                    num,
                    cst[0] / CANON_W,
                    cst[1] / CANON_H,
                    round(body.angle, 1),
                    (idx + 1) in self.sunk,
                    round(body.impact, 3),
                    cst[2] / CANON_W,
                    cst[3] / CANON_H,
                ])
            wc = self._canon_state[0]
            wx_n, wy_n, wvx_n, wvy_n = wc[0] / CANON_W, wc[1] / CANON_H, wc[2] / CANON_W, wc[3] / CANON_H
            geom = {
                'r': CANON_RADIUS / CANON_H,
                'wr': CANON_WHITE_RADIUS / CANON_H,
                'pr': CANON_POCKET_RADIUS / CANON_H,
                'aspect': CANON_W / CANON_H,
            }
        else:
            left, top, _, _ = self.bounds
            w = max(1.0, float(self.width))
            h = max(1.0, float(self.height))
            balls = []
            for idx in range(self.active_icon_count):
                body = self.icons[idx]
                num = self.ball_numbers[idx]
                balls.append([
                    num,
                    round((body.x - left) / w, 5),
                    round((body.y - top) / h, 5),
                    round(body.angle, 1),
                    (idx + 1) in self.sunk,
                    round(body.impact, 3),
                    round(body.vx / w, 4),
                    round(body.vy / h, 4),
                ])
            wx_n = round((self.white.x - left) / w, 5)
            wy_n = round((self.white.y - top) / h, 5)
            wvx_n = round(self.white.vx / w, 4)
            wvy_n = round(self.white.vy / h, 4)
            geom = {
                'r': round(self.radius / h, 6),
                'wr': round(self.white_radius / h, 6),
                'pr': round(self.pocket_radius / h, 6),
                'aspect': round(w / h, 6),
            }
        rules = self.rules
        return {
            'type': 'state',
            'serial': self.round_serial,
            'state': self.state,
            'break_shot': self.break_shot,
            'shots': self.shots,
            'play_ms': self.play_ms,
            'current_player': rules.current_player if rules else 0,
            'groups': list(rules.groups) if rules else [None, None],
            'winner': rules.winner if rules else None,
            'win_reason': rules.win_reason if rules else '',
            'notice': rules.notice if rules else '',
            'foul': rules.foul if rules else False,
            'guide_allowed': self.guide_allowed,
            'match_started': self.lan_match_started,
            'names': list(rules.player_names) if rules else ['房主', '客队'],
            'geom': geom,
            'white': {
                'x': wx_n,
                'y': wy_n,
                'vx': wvx_n,
                'vy': wvy_n,
                'sunk': self.white_sunk,
                'aim': [float(self.aim[0]), float(self.aim[1])],
                'charge': float(self.charge),
                'spin': [float(self.spin[0]), float(self.spin[1])],
            },
            'balls': balls,
        }

    def apply_lan_state(self, msg: dict, *, online_sim: bool = False, force: bool = False) -> bool:
        """Apply a Host state frame onto a LAN/Online Guest table. Returns True if sprites/geometry changed."""
        if not self.is_eight_ball or self.rules is None:
            return False
        left, top, _, _ = self.bounds
        w = float(self.width)
        h = float(self.height)
        self._guest_extrap_age = 0.0

        incoming_state = str(msg.get('state', self.state))
        incoming_shots = int(msg.get('shots', self.shots))
        incoming_serial = int(msg.get('serial', self.round_serial))

        # When Online Guest is running deterministic local 60 FPS physics for the current shot:
        # 1) Ignore stale in-flight pre-shot packets (incoming_shots < _guest_sim_shots) while Host hasn't processed our shot yet!
        # 2) Ignore stale mid-roll snapshots for the same shot so network latency never yanks rolling balls backward!
        if (
            online_sim
            and not force
            and self._guest_sim_active
            and incoming_serial == self.round_serial
            and getattr(self, '_guest_sim_elapsed', 0.0) < 12.0
        ):
            if incoming_shots < self._guest_sim_shots:
                return False
            if incoming_shots == self._guest_sim_shots and incoming_state in ('stroke', 'rolling'):
                return False

        was_simulating = bool(self._guest_sim_active)
        if force or incoming_state not in ('stroke', 'rolling') or incoming_serial != self.round_serial:
            self._guest_sim_active = False

        rack_changed = False
        geom = msg.get('geom')
        if isinstance(geom, dict):
            if 'aspect' in geom:
                try:
                    asp = float(geom['aspect'])
                    if 0.5 <= asp <= 5.0:
                        self._host_aspect = asp
                except (TypeError, ValueError):
                    pass
            # Mirror Host's exact normalized radii so Guest's aim guide matches Host's physics 1:1!
            new_r = float(geom.get('r', self.radius / h)) * h
            new_wr = float(geom.get('wr', self.white_radius / h)) * h
            new_pr = float(geom.get('pr', self.pocket_radius / h)) * h
            if abs(new_r - self.radius) > 0.35 or abs(new_wr - self.white_radius) > 0.35:
                self.radius = new_r
                self.white_radius = new_wr
                self.white.radius = new_wr
                for icon_body in self.icons:
                    icon_body.radius = new_r
                rack_changed = True
            if abs(new_pr - self.pocket_radius) > 0.35:
                self.pocket_radius = new_pr

        balls = msg.get('balls') or []
        new_serial = int(msg.get('serial', self.round_serial))
        if new_serial != self.round_serial:
            self.round_serial = new_serial
            self.exits.clear()
            rack_changed = True

        smooth_settle = (
            online_sim
            and not force
            and not rack_changed
            and was_simulating
            and incoming_state in ('ready', 'ball_in_hand', 'return_white', 'finished')
        )
        if not smooth_settle:
            self._guest_settle_targets = {}
        else:
            new_settle = {}

        for idx, entry in enumerate(balls):
            if idx >= self.active_icon_count or len(entry) < 6:
                continue
            num, nx, ny, angle, is_sunk, impact = entry[:6]
            num = int(num)
            if self.ball_numbers[idx] != num:
                self.ball_numbers[idx] = num
                self.body_numbers[id(self.icons[idx])] = num
                rack_changed = True
            body = self.icons[idx]
            was_sunk = (idx + 1) in self.sunk
            fx = float(nx)
            fy = float(ny)
            fvx = float(entry[6]) if len(entry) >= 8 else 0.0
            fvy = float(entry[7]) if len(entry) >= 8 else 0.0
            if self._canon_state is not None:
                self._canon_state[idx + 1] = [fx * CANON_W, fy * CANON_H, fvx * CANON_W, fvy * CANON_H]
            tx = left + fx * w
            ty = top + fy * h
            if smooth_settle and not is_sunk and not was_sunk:
                dist = math.hypot(tx - body.x, ty - body.y)
                if 0.5 < dist <= 140.0:
                    new_settle[idx + 1] = (tx, ty)
                else:
                    body.x = tx
                    body.y = ty
            else:
                body.x = tx
                body.y = ty
            body.angle = float(angle)
            body.impact = float(impact)
            body.vx = fvx * w
            body.vy = fvy * h
            if is_sunk:
                self.sunk.add(idx + 1)
                if not was_sunk and not rack_changed:
                    pocket = min(self.pockets, key=lambda p: (body.x - p[0]) ** 2 + (body.y - p[1]) ** 2)
                    self._start_exit(idx + 1, body, pocket)
            else:
                self.sunk.discard(idx + 1)
                self.exits.pop(idx + 1, None)

        prev_state = self.state
        prev_player = self.rules.current_player
        self.state = str(msg.get('state', self.state))
        self.break_shot = bool(msg.get('break_shot', self.break_shot))
        self.shots = int(msg.get('shots', self.shots))
        self.guide_allowed = bool(msg.get('guide_allowed', self.guide_allowed))
        if 'match_started' in msg:
            self.lan_match_started = bool(msg['match_started'])
        self.rules.current_player = int(msg.get('current_player', 0))
        groups = msg.get('groups')
        if isinstance(groups, list) and len(groups) == 2:
            self.rules.groups = [groups[0], groups[1]]
        self.rules.winner = msg.get('winner')
        self.rules.win_reason = str(msg.get('win_reason', ''))
        self.rules.notice = str(msg.get('notice', ''))
        self.rules.foul = bool(msg.get('foul', False))
        names = msg.get('names')
        if isinstance(names, list) and len(names) >= 2:
            self.rules.set_player_names(names[0], names[1])
            self.custom_player_names = list(self.rules.player_names)

        white_info = msg.get('white') or {}
        wfx = float(white_info.get('x', 0.2))
        wfy = float(white_info.get('y', 0.5))
        wfvx = float(white_info.get('vx', 0.0))
        wfvy = float(white_info.get('vy', 0.0))
        if self._canon_state is not None:
            self._canon_state[0] = [wfx * CANON_W, wfy * CANON_H, wfvx * CANON_W, wfvy * CANON_H]
        wtx = left + wfx * w
        wty = top + wfy * h
        was_white_sunk = self.white_sunk
        self.white_sunk = bool(white_info.get('sunk', False))
        if smooth_settle and not self.white_sunk and not was_white_sunk:
            wdist = math.hypot(wtx - self.white.x, wty - self.white.y)
            if 0.5 < wdist <= 140.0:
                new_settle[0] = (wtx, wty)
            else:
                self.white.x = wtx
                self.white.y = wty
        else:
            self.white.x = wtx
            self.white.y = wty
        if smooth_settle:
            self._guest_settle_targets = new_settle
        self.white.vx = wfvx * w
        self.white.vy = wfvy * h
        if self.white_sunk:
            self.sunk.add(0)
        else:
            self.sunk.discard(0)

        # Avoid overwriting Guest's own live aim/charge/spin while Guest is actively aiming.
        guest_aiming_now = (
            self.lan_role == 'guest'
            and self.lan_match_started
            and self.lan_local_player is not None
            and self.rules.current_player == self.lan_local_player
            and self.state == 'ready'
            and prev_state == 'ready'
            and prev_player == self.lan_local_player
            and not rack_changed
        )
        if not guest_aiming_now:
            aim = white_info.get('aim')
            if isinstance(aim, list) and len(aim) == 2:
                length = math.hypot(float(aim[0]), float(aim[1]))
                if length > 1e-6:
                    target_aim = self.host_aim_to_screen_aim(float(aim[0]) / length, float(aim[1]) / length)
                    if online_sim and not force and self.state == 'ready' and prev_state == 'ready' and not rack_changed:
                        self._remote_aim_target = target_aim
                    else:
                        self.aim = target_aim
                        self._remote_aim_target = target_aim
            target_charge = float(white_info.get('charge', 0.0))
            if online_sim and not force and self.state == 'ready' and prev_state == 'ready' and not rack_changed:
                self._remote_charge_target = target_charge
            else:
                self.charge = target_charge
                self._remote_charge_target = target_charge
            spin = white_info.get('spin')
            if isinstance(spin, list) and len(spin) == 2:
                self.spin = clamp_spin(float(spin[0]), float(spin[1]))
        else:
            self._remote_aim_target = None
            self._remote_charge_target = None

        self.poses = self._poses()
        # Only push Tk UI snapshot when state/turn/count/notice changes (avoid flooding Tk at 60Hz!).
        if self.snapshot_sink is not None:
            sig = (self.round_serial, self.state, self.rules.current_player,
                   self.pocketed_icons, self.rules.notice, self.lan_match_started)
            if sig != getattr(self, '_last_guest_snap_sig', None):
                self._last_guest_snap_sig = sig
                self.snapshot_sink(self.snapshot())
        return rack_changed

    def apply_lan_aim_sync(self, msg: dict):
        """Apply a tiny 75-byte Host ``aim_sync`` packet onto Guest while balls are stationary."""
        if not self.is_eight_ball or self.rules is None:
            return
        if self._guest_sim_active or self.state != 'ready':
            return
        # Never overwrite Guest's own live aim while Guest is actively aiming.
        if (
            self.lan_role == 'guest'
            and self.lan_match_started
            and self.lan_local_player is not None
            and self.rules.current_player == self.lan_local_player
        ):
            return
        aim = msg.get('aim')
        if isinstance(aim, list) and len(aim) == 2:
            length = math.hypot(float(aim[0]), float(aim[1]))
            if length > 1e-6:
                self._remote_aim_target = self.host_aim_to_screen_aim(float(aim[0]) / length, float(aim[1]) / length)
        if 'charge' in msg:
            self._remote_charge_target = max(0.0, min(1.0, float(msg.get('charge', 0.0))))
        spin = msg.get('spin')
        if isinstance(spin, list) and len(spin) == 2:
            self.spin = clamp_spin(float(spin[0]), float(spin[1]))

    def apply_remote_aim(self, dx: float, dy: float, charge: float, spin=None, *, player_index: int = 1):
        """Host applies a seated remote player's live aim, charge, and spin preview."""
        if self.mode != MODE_8BALL_LAN or not self.lan_match_started or self.rules is None:
            return
        if self.rules.current_player != player_index or self.state != 'ready':
            return
        length = math.hypot(dx, dy)
        if length > 1e-6:
            self.aim = (dx / length, dy / length)
        self.charge = max(0.0, min(1.0, float(charge)))
        if spin is not None and len(spin) == 2:
            self.spin = clamp_spin(float(spin[0]), float(spin[1]))

    def apply_remote_shoot(self, dx: float, dy: float, power: float, spin, now: float, *, player_index: int = 1) -> bool:
        """Host executes a seated remote player's strike command."""
        if self.mode != MODE_8BALL_LAN or not self.lan_match_started or self.rules is None:
            return False
        if self.rules.current_player != player_index or self.state != 'ready':
            return False
        length = math.hypot(dx, dy)
        if length > 1e-6:
            self.aim = (dx / length, dy / length)
        spin_pair = (float(spin[0]), float(spin[1])) if (spin is not None and len(spin) == 2) else (0.0, 0.0)
        return self.shoot(max(MIN_SHOT_CHARGE, min(1.0, float(power))), now, spin=spin_pair)

    def apply_remote_place_white(self, nx: float, ny: float, *, player_index: int = 1) -> bool:
        """Host executes a seated remote player's normalized free-ball placement."""
        if self.mode != MODE_8BALL_LAN or not self.lan_match_started or self.rules is None:
            return False
        if self.rules.current_player != player_index:
            return False
        left, top, right, bottom = self.bounds
        r = self.white.radius
        fnx = float(nx)
        fny = float(ny)
        x = max(left + r, min(right - r, left + fnx * self.width))
        y = max(top + r, min(bottom - r, top + fny * self.height))
        if self.place_white(x, y):
            if self._canon_state is not None:
                # Preserve Guest's exact normalized canonical coordinates with zero screen-scale round-trip!
                self._canon_state[0] = [
                    max(CANON_WHITE_RADIUS, min(CANON_W - CANON_WHITE_RADIUS, fnx * CANON_W)),
                    max(CANON_WHITE_RADIUS, min(CANON_H - CANON_WHITE_RADIUS, fny * CANON_H)),
                    0.0, 0.0,
                ]
                self._sync_screen_from_canon()
            return True
        # Minor float/aspect rounding near a ball or pocket edge: nudge up to 16px to honor Guest's valid click
        for rad in (3.0, 6.0, 10.0, 16.0):
            for ang in range(0, 360, 30):
                tx = max(left + r, min(right - r, x + math.cos(math.radians(ang)) * rad))
                ty = max(top + r, min(bottom - r, y + math.sin(math.radians(ang)) * rad))
                if self.place_white(tx, ty):
                    return True
        return False

    def _poses(self):
        result = []
        for index, (body, (w, h)) in enumerate(zip(self.icons, self.sizes)):
            if self.is_eight_ball and index < self.active_icon_count:
                side = self.radius * 2
                result.append((body.x, body.y, max(1, round(side * (1 + body.impact * .30))),
                               max(1, round(side * (1 - body.impact * .45))), body.angle, 0, 0.))
            else:
                ratio = self.tile / max(w, h)
                result.append((body.x, body.y, max(1, round(w * ratio * (1 + body.impact * .64))),
                               max(1, round(h * ratio * (1 - body.impact))), body.angle, 0, 0.))
        return result
