"""Standard 8-ball pool rules, ball styling metadata, rack layout, and AI shot selection.

Ball numbers follow standard American 8-ball pool:
- 1..7: Solids (全色)
- 8: Black 8-ball (黑8)
- 9..15: Stripes (花色)
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

MODE_CLASSIC = 'classic'
MODE_8BALL_AI = '8ball_ai'
MODE_8BALL_PVP = '8ball_pvp'
MODE_8BALL_LAN = '8ball_lan'
MODES = (MODE_8BALL_AI, MODE_8BALL_PVP, MODE_CLASSIC)
ALL_MODES = (MODE_8BALL_AI, MODE_8BALL_PVP, MODE_8BALL_LAN, MODE_CLASSIC)

MODE_LABELS = {
    MODE_8BALL_AI: '黑8 人机',
    MODE_8BALL_PVP: '黑8 双人',
    MODE_8BALL_LAN: '黑8 联机',
    MODE_CLASSIC: '经典清台',
}

# Standard WPA pool ball RGB colors keyed by 1..8 (9..15 reuse 1..7 as stripes).
BALL_COLORS = {
    1: (242, 198, 48),   # Yellow
    2: (38, 107, 232),   # Blue
    3: (224, 52, 48),    # Red
    4: (126, 62, 224),   # Purple
    5: (242, 118, 28),   # Orange
    6: (28, 148, 68),    # Green
    7: (146, 38, 52),    # Maroon
    8: (20, 24, 29),     # Black
}


def ball_group(number: int) -> str:
    """Return ``'solid'`` (1..7), ``'eight'`` (8), or ``'stripe'`` (9..15)."""
    if 1 <= number <= 7:
        return 'solid'
    if number == 8:
        return 'eight'
    if 9 <= number <= 15:
        return 'stripe'
    raise ValueError(f'Invalid 8-ball number: {number!r}')


def ball_color(number: int) -> tuple[int, int, int]:
    """Return the signature RGB color of ball ``1..15``."""
    if number == 8:
        return BALL_COLORS[8]
    if 1 <= number <= 7:
        return BALL_COLORS[number]
    if 9 <= number <= 15:
        return BALL_COLORS[number - 8]
    raise ValueError(f'Invalid 8-ball number: {number!r}')


def group_label(group: str | None) -> str:
    if group == 'solid':
        return '全色 1-7'
    if group == 'stripe':
        return '花色 9-15'
    if group == 'eight':
        return '黑8'
    return '未分球'


def standard_rack_numbers(rng=None) -> list[int]:
    """Return 15 ball numbers in standard 8-ball triangle order.

    Layout order matches ``BilliardsMotion.rack`` (columns 0..4 from apex to base):
    - index 0 (col 0, row 0): apex -> ball 1 (solid)
    - index 4 (col 2, row 1): center -> ball 8 (black 8)
    - index 10 (col 4, row 0) & index 14 (col 4, row 4): back corners -> one solid, one stripe
    """
    gen = rng if rng is not None else random
    solids = [2, 3, 4, 5, 6, 7]
    stripes = [9, 10, 11, 12, 13, 14, 15]
    gen.shuffle(solids)
    gen.shuffle(stripes)
    corner_solid = solids.pop()
    corner_stripe = stripes.pop()
    if gen.random() < 0.5:
        top_corner, bottom_corner = corner_solid, corner_stripe
    else:
        top_corner, bottom_corner = corner_stripe, corner_solid

    middle = solids + stripes
    gen.shuffle(middle)

    rack = [0] * 15
    rack[0] = 1
    rack[4] = 8
    rack[10] = top_corner
    rack[14] = bottom_corner
    it = iter(middle)
    for idx in range(15):
        if rack[idx] == 0:
            rack[idx] = next(it)
    return rack


@dataclass
class ShotOutcome:
    """Result of evaluating one completed 8-ball shot."""

    next_player: int
    ball_in_hand: bool = False
    spot_eight: bool = False
    winner: int | None = None
    reason: str = ''
    foul: bool = False
    notice: str = ''


class EightBallRules:
    """State machine for standard 8-ball pool rules (solids 1-7, stripes 9-15, black 8)."""

    def __init__(self, mode: str = MODE_8BALL_AI, player_names: tuple[str, str] | list[str] | None = None):
        self.mode = mode
        self.current_player = 0  # 0 = P1 (human / host), 1 = P2 (human / AI / guest)
        self.groups: list[str | None] = [None, None]
        self.winner: int | None = None
        self.win_reason: str = ''
        self.player_names: list[str] = self._default_names(mode, player_names)
        self.notice: str = f'{self.player_names[0]}开球！开球未进将交换球权'
        self.foul: bool = False

    @staticmethod
    def _default_names(mode: str, custom) -> list[str]:
        if custom and len(custom) >= 2:
            p0 = str(custom[0]).strip() or ('房主' if mode == MODE_8BALL_LAN else '玩家1')
            p1 = str(custom[1]).strip() or ('电脑' if mode == MODE_8BALL_AI else '对手' if mode == MODE_8BALL_LAN else '玩家2')
            return [p0[:16], p1[:16]]
        if mode == MODE_8BALL_AI:
            return ['你', '电脑']
        if mode == MODE_8BALL_LAN:
            return ['房主', '客队']
        return ['玩家1', '玩家2']

    def set_player_names(self, p0: str | None = None, p1: str | None = None):
        if p0 is not None and str(p0).strip():
            self.player_names[0] = str(p0).strip()[:16]
        if p1 is not None and str(p1).strip():
            self.player_names[1] = str(p1).strip()[:16]

    def player_name(self, player: int) -> str:
        if 0 <= player < len(self.player_names):
            return self.player_names[player]
        return '玩家1' if player == 0 else '玩家2'

    def is_ai_player(self, player: int | None = None) -> bool:
        who = self.current_player if player is None else player
        return self.mode == MODE_8BALL_AI and who == 1

    def remaining_in_group(self, group: str, alive_numbers: set[int]) -> int:
        return sum(1 for num in alive_numbers if ball_group(num) == group)

    def target_group_for(self, player: int, alive_numbers: set[int]) -> str | None:
        """Return ``'solid'``, ``'stripe'``, ``'eight'``, or ``None`` (open table)."""
        assigned = self.groups[player]
        if assigned is None:
            return None
        if self.remaining_in_group(assigned, alive_numbers) == 0:
            return 'eight'
        return assigned

    def is_legal_first_hit(self, player: int, ball_number: int, alive_numbers: set[int], *, is_break: bool = False) -> bool:
        if is_break:
            return True
        target = self.target_group_for(player, alive_numbers)
        hit_group = ball_group(ball_number)
        if target is None:
            # On an open table, hitting any solid or stripe first is legal; hitting 8 first is a foul.
            return hit_group in ('solid', 'stripe')
        return hit_group == target

    def evaluate_shot(
        self,
        *,
        was_break: bool,
        first_hit: int | None,
        pocketed: list[int],
        scratch: bool,
        alive_before: set[int],
        alive_after: set[int],
    ) -> ShotOutcome:
        """Apply standard 8-ball rules after all balls come to rest."""
        player = self.current_player
        opponent = 1 - player
        pname = self.player_name(player)
        oname = self.player_name(opponent)

        target_before = self.target_group_for(player, alive_before)
        eight_potted = 8 in pocketed

        # Determine foul conditions.
        foul_reason = ''
        if scratch:
            foul_reason = '母球落袋'
        elif first_hit is None:
            foul_reason = '未碰到任何球'
        elif not self.is_legal_first_hit(player, first_hit, alive_before, is_break=was_break):
            if target_before is None:
                foul_reason = '未分球时先碰黑8'
            elif target_before == 'eight':
                foul_reason = '应先击打黑8'
            else:
                foul_reason = f'未先碰到己方球（{group_label(target_before)}）'

        is_foul = bool(foul_reason)

        # 1. Special handling when 8-ball is pocketed.
        if eight_potted:
            if was_break:
                # Standard friendly WPA rule on break: spot the 8-ball back on the table.
                if is_foul:
                    self.current_player = opponent
                    self.foul = True
                    self.notice = f'{pname}开球犯规（{foul_reason}），黑8复位，{oname}自由球'
                    return ShotOutcome(opponent, ball_in_hand=True, spot_eight=True, foul=True, notice=self.notice)
                non_eight = [n for n in pocketed if n != 8]
                if non_eight:
                    self.foul = False
                    self.notice = f'{pname}开球黑8落袋已复位，有进球继续击球'
                    return ShotOutcome(player, spot_eight=True, notice=self.notice)
                self.current_player = opponent
                self.foul = False
                self.notice = f'{pname}开球黑8落袋已复位，换{oname}击球'
                return ShotOutcome(opponent, spot_eight=True, notice=self.notice)

            # Non-break 8-ball pocketed: decide win/loss immediately.
            if target_before == 'eight' and not is_foul:
                self.winner = player
                self.win_reason = f'{pname}清台并合法打进黑8！'
                self.foul = False
                self.notice = f'{pname}获胜！'
                return ShotOutcome(player, winner=player, reason=self.win_reason, notice=self.notice)

            self.winner = opponent
            if target_before != 'eight':
                self.win_reason = f'{pname}提前打进黑8判负，{oname}获胜！'
            else:
                self.win_reason = f'{pname}打进黑8时犯规（{foul_reason}）判负，{oname}获胜！'
            self.foul = True
            self.notice = f'{oname}获胜！'
            return ShotOutcome(opponent, winner=opponent, reason=self.win_reason, foul=True, notice=self.notice)

        # 2. Regular foul (8-ball still on table).
        if is_foul:
            self.current_player = opponent
            self.foul = True
            self.notice = f'{pname}犯规（{foul_reason}），{oname}获得自由球'
            return ShotOutcome(opponent, ball_in_hand=True, foul=True, notice=self.notice)

        self.foul = False
        solids_potted = [n for n in pocketed if ball_group(n) == 'solid']
        stripes_potted = [n for n in pocketed if ball_group(n) == 'stripe']

        # 3. Break shot without foul: potting one group assigns it immediately; mixed stays open.
        if was_break:
            if solids_potted and not stripes_potted:
                self.groups[player] = 'solid'
                self.groups[opponent] = 'stripe'
                extra = '，可打黑8！' if self.remaining_in_group('solid', alive_after) == 0 else ''
                self.notice = f'{pname}开球打进全色，锁定{group_label("solid")}，继续击球{extra}'
                return ShotOutcome(player, notice=self.notice)
            if stripes_potted and not solids_potted:
                self.groups[player] = 'stripe'
                self.groups[opponent] = 'solid'
                extra = '，可打黑8！' if self.remaining_in_group('stripe', alive_after) == 0 else ''
                self.notice = f'{pname}开球打进花色，锁定{group_label("stripe")}，继续击球{extra}'
                return ShotOutcome(player, notice=self.notice)
            if solids_potted and stripes_potted:
                self.notice = f'{pname}开球全色和花色均进，暂未分球，继续击球选边'
                return ShotOutcome(player, notice=self.notice)
            self.current_player = opponent
            self.notice = f'开球未进，换{oname}击球（未分球）'
            return ShotOutcome(opponent, notice=self.notice)

        # 4. Open table group assignment.
        if self.groups[player] is None:
            non_eight = [n for n in pocketed if n != 8]
            if non_eight:
                # Assign group from the first non-8 ball pocketed (if only one type, unambiguous).
                if solids_potted and not stripes_potted:
                    chosen = 'solid'
                elif stripes_potted and not solids_potted:
                    chosen = 'stripe'
                else:
                    chosen = ball_group(non_eight[0])
                other = 'stripe' if chosen == 'solid' else 'solid'
                self.groups[player] = chosen
                self.groups[opponent] = other
                extra = '，可打黑8！' if self.remaining_in_group(chosen, alive_after) == 0 else ''
                self.notice = f'{pname}锁定{group_label(chosen)}，继续击球{extra}'
                return ShotOutcome(player, notice=self.notice)
            self.current_player = opponent
            self.notice = f'未进球，换{oname}击球（未分球）'
            return ShotOutcome(opponent, notice=self.notice)

        # 5. Groups already assigned.
        my_group = self.groups[player]
        potted_own = solids_potted if my_group == 'solid' else stripes_potted
        if potted_own:
            rem = self.remaining_in_group(my_group, alive_after)
            if rem == 0:
                self.notice = f'{pname}已清完{group_label(my_group)}，继续攻打黑8！'
            else:
                self.notice = f'{pname}进球！{group_label(my_group)}还剩 {rem} 颗，继续击球'
            return ShotOutcome(player, notice=self.notice)

        self.current_player = opponent
        next_target = self.target_group_for(opponent, alive_after)
        if next_target == 'eight':
            self.notice = f'换{oname}击球（攻打黑8！）'
        else:
            self.notice = f'换{oname}击球（{group_label(next_target)}）'
        return ShotOutcome(opponent, notice=self.notice)


def choose_ai_ball_in_hand(table, legal_indices: list[int], all_indices: list[int]) -> tuple[float, float]:
    """Choose a strong, legal cue-ball placement for the AI on ball-in-hand."""
    left, top, right, bottom = table.bounds
    wr = table.white.radius
    all_bodies = [table.icons[idx - 1] for idx in all_indices]
    best = None

    for idx in legal_indices:
        target = table.icons[idx - 1]
        others = [table.icons[i - 1] for i in all_indices if i != idx]
        for px, py in table.pockets:
            dx, dy = px - target.x, py - target.y
            dist_pocket = math.hypot(dx, dy)
            if dist_pocket < 1:
                continue
            ux, uy = dx / dist_pocket, dy / dist_pocket
            if not table._clear(target.x, target.y, px, py, others, target.radius):
                continue
            contact = target.radius + wr
            gx, gy = target.x - ux * contact, target.y - uy * contact
            for standoff in (3.2 * wr, 4.8 * wr, 2.2 * wr, 6.5 * wr):
                cx = gx - ux * standoff
                cy = gy - uy * standoff
                if not (left + wr + 2 <= cx <= right - wr - 2 and top + wr + 2 <= cy <= bottom - wr - 2):
                    continue
                if any(math.hypot(cx - ox, cy - oy) < table.pocket_radius + wr + 4 for ox, oy in table.pockets):
                    continue
                if any(math.hypot(cx - b.x, cy - b.y) < wr + b.radius + 4 for b in all_bodies):
                    continue
                if not table._clear(cx, cy, gx, gy, others, wr):
                    continue
                score = dist_pocket + standoff * 0.4
                if best is None or score < best[0]:
                    best = (score, cx, cy)
                break

    if best is not None:
        return best[1], best[2]

    # Fallback: scan clean grid points.
    for fx in (.20, .32, .45, .58, .72, .82):
        for fy in (.50, .30, .70, .20, .80):
            cx = left + table.width * fx
            cy = top + table.height * fy
            if any(math.hypot(cx - ox, cy - oy) < table.pocket_radius + wr + 2 for ox, oy in table.pockets):
                continue
            if any(math.hypot(cx - b.x, cy - b.y) < wr + b.radius + 3 for b in all_bodies):
                continue
            return cx, cy
    return left + table.width * .20, (top + bottom) / 2


def plan_ai_shot(
    table,
    legal_indices: list[int],
    all_indices: list[int],
    *,
    is_break: bool = False,
    rng=None,
) -> tuple[tuple[float, float], float]:
    """Return ``((aim_dx, aim_dy), power)`` for the AI's shot."""
    gen = rng if rng is not None else random
    white = table.white
    if is_break:
        dx, dy = 1.0, gen.uniform(-0.025, 0.025)
        norm = math.hypot(dx, dy)
        return (dx / norm, dy / norm), gen.uniform(0.84, 0.96)

    left, top, right, bottom = table.bounds
    wr = white.radius
    candidates = []

    for idx in legal_indices:
        target = table.icons[idx - 1]
        others = [table.icons[i - 1] for i in all_indices if i != idx]
        for px, py in table.pockets:
            dx, dy = px - target.x, py - target.y
            dist_pocket = math.hypot(dx, dy)
            if dist_pocket < 1:
                continue
            ux, uy = dx / dist_pocket, dy / dist_pocket
            contact = target.radius + wr
            gx, gy = target.x - ux * contact, target.y - uy * contact
            if not (left + wr <= gx <= right - wr and top + wr <= gy <= bottom - wr):
                continue
            wx, wy = gx - white.x, gy - white.y
            approach = math.hypot(wx, wy)
            if approach < 1:
                continue
            alignment = (wx * ux + wy * uy) / approach
            if alignment <= 0.28:
                continue
            if not (table._clear(white.x, white.y, gx, gy, others, wr)
                    and table._clear(target.x, target.y, px, py, others, target.radius)):
                continue
            # Prefer straight, shorter shots.
            score = (approach + dist_pocket * 1.15) / (alignment ** 1.35)
            candidates.append((score, wx / approach, wy / approach, approach + dist_pocket, alignment))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        _, ax, ay, total_dist, alignment = candidates[0]
        # Slight human-like angular variance (around +/-0.7 degrees).
        jitter = math.radians(gen.uniform(-0.7, 0.7))
        ca, sa = math.cos(jitter), math.sin(jitter)
        ax, ay = ax * ca - ay * sa, ax * sa + ay * ca
        norm = max(1e-6, math.hypot(ax, ay))
        base_power = 0.26 + 0.44 * min(1.0, total_dist / max(1.0, table.width * 1.15))
        if alignment < 0.65:
            base_power = min(0.82, base_power + 0.12)
        power = max(0.24, min(0.88, base_power + gen.uniform(-0.04, 0.05)))
        return (ax / norm, ay / norm), power

    # Fallback: hit any unobstructed legal ball cleanly (avoid foul).
    fallback = []
    for idx in legal_indices:
        target = table.icons[idx - 1]
        others = [table.icons[i - 1] for i in all_indices if i != idx]
        clear = table._clear(white.x, white.y, target.x, target.y, others, wr * 0.92)
        dist = math.hypot(target.x - white.x, target.y - white.y)
        fallback.append((0 if clear else 1, dist, target))

    if fallback:
        fallback.sort(key=lambda item: (item[0], item[1]))
        _, dist, target = fallback[0]
        dx, dy = target.x - white.x, target.y - white.y
        norm = max(1e-6, math.hypot(dx, dy))
        return (dx / norm, dy / norm), max(0.32, min(0.65, 0.30 + dist / max(1.0, table.width) * 0.35))

    return (1.0, 0.0), 0.45
