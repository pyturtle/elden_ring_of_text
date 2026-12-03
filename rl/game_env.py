"""Gymnasium environment that plays the real text_based_game/main.py.

The game runs unmodified in its own thread. Every input() call either gets an automatic answer
(lore, "press enter", ...) or pauses the game and becomes one decision for the agent.
"""
import builtins
import os
import queue
import random
import sys
import threading
import time

import gymnasium as gym
import numpy as np

GAME_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "text_based_game"))
MAIN = os.path.join(GAME_DIR, "main.py")
FINAL_DISTANCE = 285
START_DISTANCE = {"full": 0, "stage2": 165, "stage3": 255}

# Reward: winning (+1) always beats any amount of shaping (~0.68 max), and nothing rewards stalling.
# Killing the dragon after the deadline is the lesser ending, so it earns less than an on-time win.
REWARD = dict(win=1.0, late_win=0.5, death=-1.0, per_15km=0.02, boss=0.15)
BOSS_MILESTONES = (165, 255)  # distance only reaches these once the leader / minotaur is dead

FIGHT = ["sword", "bow", "magic", "potion", "magic heal"]
PICKS = ["armour", "healing pots", "mana pots", "totem of undying", "lucky coin"]
BUYS = ["rations", "healing pots", "mana pots", "arrows", "lucky coin", "totem of undying"]
YES, NO = len(FIGHT), len(FIGHT) + 1
PICK0 = NO + 1
BUY0 = PICK0 + len(PICKS)
DONE = BUY0 + len(BUYS)
N_ACTIONS = DONE + 1
ACTION_NAMES = FIGHT + ["yes", "no"] + [f"pick {p}" for p in PICKS] + [f"buy {b}" for b in BUYS] + ["done shopping"]

KINDS = ["fight", "item", "shop", "sleep", "forge", "forge_more", "between_heal"]
ENEMIES = ["ghoul", "thief", "undead_skeleton_knight", "undead_skeleton", "spider", "mother_spider", "bat",
           "minotaur", "undead_skeleton_leader", "dragon", "zombie", "spitfire"]
OBS_SIZE = len(KINDS) + 26 + (len(ENEMIES) + 20) + 3 * len(BUYS) + 2 + 3

AUTO = [  # (prompt contains, answer) for prompts the agent doesn't decide
    ("skip the lore", "y"), ("guide on how to play", "n"), ("caverns or around", "c"),
    ("would you like to shop", "y"), ("press enter", ""),
]
DECISIONS = [
    ("what is item number", "item"), ("select which item", "shop"), ("upgrade your armour", "forge"),
    ("continue upgrading", "forge_more"), ("want to sleep", "sleep"), ("use a healing pot", "between_heal"),
    ("what do you choose to do", "fight"),
]


def _is_game_thread():
    return getattr(threading.current_thread(), "game", None) is not None


class _GameThreadsQuiet:
    """sys.stdout stand-in that drops the game's output but passes everything else through."""

    def __init__(self, real):
        self.real = real

    def write(self, s):
        return len(s) if _is_game_thread() else self.real.write(s)

    def flush(self):
        if not _is_game_thread():
            self.real.flush()

    def __getattr__(self, name):
        return getattr(self.real, name)


_CODE = None


def _patch_process():
    """Route input()/sleep()/os.system() from game threads to the env; leave other threads alone."""
    global _CODE
    if _CODE is not None:
        return
    real_input, real_sleep, real_system = builtins.input, time.sleep, os.system
    builtins.input = lambda prompt="": (threading.current_thread().game.input(prompt) if _is_game_thread()
                                        else real_input(prompt))
    time.sleep = lambda seconds: None if _is_game_thread() else real_sleep(seconds)
    os.system = lambda command: 0 if _is_game_thread() else real_system(command)
    sys.stdout = _GameThreadsQuiet(sys.stdout)
    sys.path.insert(0, GAME_DIR)
    with open(MAIN) as f:
        _CODE = compile(f.read(), MAIN, "exec")


def _frames():
    found = {}
    f = sys._getframe(1)
    while f:
        name = f.f_code.co_name
        if name in ("fight", "shop", "armoury", "healing") and name not in found:
            found[name] = f.f_locals
        if name == "<module>" and f.f_code.co_filename == MAIN:
            found["main"] = f.f_globals
        f = f.f_back
    return found


def _adjusted(dmg, enemy, weapon):
    # mirrors the game: 1 = sword, 2 = bow, 3 = magic
    if enemy.weakness == weapon:
        dmg = dmg // 4 * 5
    if enemy.strength == weapon:
        dmg = dmg // 4 * 3
    return dmg


def _observe(kind, fr):
    main = fr["main"]
    st = dict(main)
    for name in ("healing", "armoury", "shop", "fight"):
        st.update(fr.get(name, {}))
    hp, base_hp = st["hp"], max(1, st["base_hp"])
    distance, inventory = st["distance"], st["inventory"]
    obs = [float(kind == k) for k in KINDS]

    fight = fr.get("fight")
    dmg = st["dmg"]
    obs += [
        hp / base_hp, base_hp / 400, st["lv"] / 20, st["xp"] / max(1, st["xp_base"]), st["gold"] / 500,
        st["rations"] / 10, st["healing_pots"] / 10, st["mana_pots"] / 10, st["arrows"] / 30, st["armour_lv"] / 5,
        distance / FINAL_DISTANCE, st["day"] / st.get("deadline", 20), dmg / 100,
        dmg / max(1, fight["dmg_base"]) if fight else 1.0, (fight["critrate"] / 10) if fight else 0.0,
        inventory.count("lucky coin") / 3, float("totem of undying" in inventory),
        float("Golden Skull" in inventory), float("Bull horn" in inventory),
        float(distance < 165), float(165 <= distance < 255), float(distance >= 255),
        max(0, (FINAL_DISTANCE - distance) // 15 - st["rations"]) / 20, main.get("mobs_perday", 0) / 8,
        float(st["lv"] >= 3), float(st["lv"] >= 12),
    ]

    enemy = [0.0] * (len(ENEMIES) + 20)
    if fight:
        e = fight["enemy"]
        if e.name in ENEMIES:
            enemy[ENEMIES.index(e.name)] = 1.0
        i = len(ENEMIES)
        enemy[i:i + 4] = [e.hp / max(1, e.base_hp), e.base_hp / 1000, e.attackmin / 150, e.attackmax / 150]
        enemy[i + 4 + e.strength] = 1.0
        enemy[i + 8 + e.weakness] = 1.0
        enemy[i + 12:i + 16] = [float(fight[k] is True) for k in ("passive", "passive2", "passive3", "burn")]
        enemy[i + 16] = e.charge / 3
        enemy[i + 17] = min(10, e.hp / max(1, _adjusted(dmg, e, 1))) / 10
        enemy[i + 18] = min(10, e.hp / max(1, _adjusted(dmg, e, 3) // 2 * 5)) / 10
        enemy[i + 19] = min(10, hp / max(1, e.attackmax)) / 10
    obs += enemy

    shop = fr.get("shop")
    for item in BUYS:
        if shop and item in shop["shop_inventory"]:
            stock, price = shop["shop_inventory"][item][:2]
            obs += [1.0, stock / 10, price / 250]
        else:
            obs += [0.0, 0.0, 0.0]

    cost = st["armour_lv"] * 30 + 60
    obs += [cost / 200, float(st["gold"] >= cost)]
    offer = main.get("kings_offer", [])
    obs += [main.get("i", 0) / 2 if kind == "item" else 0.0,
            float("totem of undying" in offer), float("lucky coin" in offer)]
    return np.clip(np.array(obs, dtype=np.float32), -5, 5)


def _mask(kind, fr):
    m = np.zeros(N_ACTIONS, dtype=bool)
    if kind == "fight":
        f = fr["fight"]
        can_heal = "h" in f["possible_acctions"]
        m[:5] = [True, "b" in f["attacks"], "m" in f["attacks"],
                 can_heal and "h" in f["heals"], can_heal and "m" in f["heals"]]
    elif kind == "item":
        offer = fr["main"]["kings_offer"]
        m[PICK0:PICK0 + len(PICKS)] = [p in offer for p in PICKS]
    elif kind == "shop":
        s = fr["shop"]
        for j, item in enumerate(BUYS):
            entry = s["shop_inventory"].get(item)
            m[BUY0 + j] = bool(entry) and entry[0] > 0 and entry[1] <= s["gold"]
        m[DONE] = True
    elif kind in ("forge", "forge_more"):
        st = fr["armoury"] if kind == "forge_more" else fr["main"]
        lv, inv = st["armour_lv"], st["inventory"]
        upgradable = lv < 4 or (lv == 4 and "Golden Skull" in inv and "Bull horn" in inv)
        m[YES] = upgradable and st["gold"] >= lv * 30 + 60
        m[NO] = True
    else:
        m[YES] = m[NO] = True
    return m


class _Game:
    """One playthrough of main.py on a daemon thread, handing decisions back through queues."""

    def __init__(self, kit, start, seed):
        self.kit, self.start, self.seed = kit, start, seed
        self.to_agent, self.to_game = queue.Queue(), queue.Queue()
        self.pending = []  # (prompt contains, answer) for follow-up prompts of a merged decision
        self.answers = []  # every line typed into the game: with the seed, enough to replay it exactly
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.game = self
        self.thread.start()

    def _run(self):
        random.seed(self.seed)
        try:
            exec(_CODE, {"__name__": "__main__", "__file__": MAIN})
        except SystemExit:
            pass
        except Exception as err:
            self.to_agent.put(("end", dict(outcome="crash", error=f"{type(err).__name__}: {err}")))

    def _end(self, outcome):
        main = _frames()["main"]
        self.to_agent.put(("end", dict(outcome=outcome, distance=main["distance"], day=main["day"], lv=main["lv"],
                                       on_time=outcome == "win" and main["day"] <= main.get("deadline", 20))))
        return "n"

    def input(self, prompt):
        answer = self._answer(prompt)
        self.answers.append(answer)
        return answer

    def _answer(self, prompt):
        p = str(prompt).lower()
        if self.pending:
            expected, answer = self.pending.pop(0)
            if expected in p:
                return answer
            self.pending.clear()
        if "starter kit" in p:
            return "y" if self.kit else "n"
        if "second stage" in p:
            return "y" if self.start == "stage2" else "n"
        if "third stage" in p:
            return "y" if self.start == "stage3" else "n"
        if "try your luck again" in p:
            return self._end("win")
        if "try again" in p:
            return self._end("dead")
        for text, answer in AUTO:
            if text in p:
                return answer
        for text, kind in DECISIONS:
            if text in p:
                return self._decide(kind)
        raise RuntimeError(f"unrecognised prompt: {prompt!r}")

    def _decide(self, kind):
        fr = _frames()
        self.to_agent.put(("decide", _observe(kind, fr), _mask(kind, fr), dict(distance=fr["main"]["distance"])))
        a = self.to_game.get()
        if kind == "fight":
            first, follow = ("a", "what weapon") if a < 3 else ("h", "what heal")
            self.pending = [(follow, "sbmhm"[a])]
            return first
        if kind == "item":
            return PICKS[a - PICK0]
        if kind == "shop":
            if a == DONE:
                self.pending = [("continue shopping", "n")]
                return "n"
            self.pending = [("how many", "1"), ("continue shopping", "y")]
            return BUYS[a - BUY0]
        return "y" if a == YES else "n"


class EldenRingOfTextEnv(gym.Env):
    """kit: take the starter kit. start_mix: [(start, weight)] over "full", "stage2", "stage3".
    record: include the seed and every typed answer in the episode_end info, for replays."""

    def __init__(self, kit=True, start_mix=(("full", 1.0),), max_decisions=5000, record=False):
        _patch_process()
        self.kit, self.record = kit, record
        self.starts = [s for s, _ in start_mix]
        self.weights = np.array([w for _, w in start_mix], dtype=float) / sum(w for _, w in start_mix)
        self.max_decisions = max_decisions
        self.observation_space = gym.spaces.Box(-5, 5, (OBS_SIZE,), np.float32)
        self.action_space = gym.spaces.Discrete(N_ACTIONS)
        self.game = None
        self.mask = np.ones(N_ACTIONS, dtype=bool)

    def reset(self, seed=None, options=None):
        super().reset(seed=seed)
        start = (options or {}).get("start") or self.starts[self.np_random.choice(len(self.starts), p=self.weights)]
        self.game = _Game(self.kit, start, int(self.np_random.integers(2 ** 31)))  # an unfinished game is abandoned
        self.start = start
        self.best_distance = START_DISTANCE[start]
        self.decisions = 0
        kind, obs, self.mask, _ = self.game.to_agent.get()
        return obs, dict(start=start)

    def _progress(self, distance):
        reward = 0.0
        if distance > self.best_distance:
            reward += REWARD["per_15km"] * (distance - self.best_distance) / 15
            reward += REWARD["boss"] * sum(self.best_distance < d <= distance for d in BOSS_MILESTONES)
            self.best_distance = distance
        return reward

    def step(self, action):
        self.decisions += 1
        self.game.to_game.put(int(action))
        msg = self.game.to_agent.get()
        if msg[0] == "decide":
            _, obs, self.mask, info = msg
            truncated = self.decisions >= self.max_decisions
            info = dict(start=self.start)
            if truncated:
                info["episode_end"] = dict(outcome="truncated", distance=self.best_distance, start=self.start)
            return obs, self._progress(msg[3]["distance"]), False, truncated, info
        end = msg[1]
        reward = self._progress(end.get("distance", 0))
        if end["outcome"] == "win":
            reward += REWARD["win"] if end["on_time"] else REWARD["late_win"]
        elif end["outcome"] == "dead":
            reward += REWARD["death"]
        end = dict(end, start=self.start, decisions=self.decisions, best_distance=self.best_distance)
        if self.record:
            end.update(seed=self.game.seed, answers=self.game.answers)
        return np.zeros(OBS_SIZE, dtype=np.float32), reward, True, False, dict(start=self.start, episode_end=end)

    def action_masks(self):
        return self.mask

    def __getstate__(self):
        # SB3 pickles env.action_masks to check masking support; the live game thread can't be pickled.
        return dict(self.__dict__, game=None)
