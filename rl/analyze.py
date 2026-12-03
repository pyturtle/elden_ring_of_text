"""Play a trained agent greedily and summarise its strategy, comparing games it won with games it lost.

    python analyze.py --name kit --kit --games 600
"""
import argparse
import collections
import json
import os

import numpy as np
from sb3_contrib import MaskablePPO

from game_env import ACTION_NAMES, ENEMIES, KINDS, EldenRingOfTextEnv

HERE = os.path.dirname(os.path.abspath(__file__))
P = len(KINDS)          # player block of the observation
E = P + 26              # enemy block
HP, LV, GOLD, POTS, MANA, ARMOUR, DIST, COINS = P, P + 2, P + 4, P + 6, P + 7, P + 9, P + 10, P + 15


def play(model, env, seed):
    obs, _ = env.reset(seed=seed)
    g = dict(picks=[], buys=collections.Counter(), fight=collections.Counter(), by_enemy=collections.defaultdict(
        collections.Counter), heal_hp=[], sleep=collections.Counter(), sleep_hp={"yes": [], "no": []},
        forge=collections.Counter(), between=collections.Counter())
    while True:
        kind = KINDS[int(np.argmax(obs[:P]))]
        a, _ = model.predict(obs, action_masks=env.action_masks(), deterministic=True)
        name = ACTION_NAMES[int(a)]
        if kind == "item":
            g["picks"].append(name.removeprefix("pick "))
        elif kind == "shop" and name.startswith("buy "):
            g["buys"][name.removeprefix("buy ")] += 1
        elif kind == "fight":
            g["fight"][name] += 1
            g["by_enemy"][ENEMIES[int(np.argmax(obs[E:E + len(ENEMIES)]))]][name] += 1
            if name in ("potion", "magic heal"):
                g["heal_hp"].append(float(obs[HP]))
        elif kind == "sleep":
            g["sleep"][name] += 1
            g["sleep_hp"][name].append(float(obs[HP]))
        elif kind in ("forge", "forge_more"):
            g["forge"][name] += 1
        elif kind == "between_heal":
            g["between"][name] += 1
        last = obs
        obs, _, term, trunc, info = env.step(a)
        if term or trunc:
            g.update(info["episode_end"], final_armour=round(float(last[ARMOUR]) * 5),
                     final_coins=round(float(last[COINS]) * 3), final_lv=round(float(last[LV]) * 20))
            return g


def summarise(games, label):
    n = len(games)
    if not n:
        return {}
    per_game = lambda f: sum(f(g) for g in games) / n
    fight = sum((g["fight"] for g in games), collections.Counter())
    by_enemy = collections.defaultdict(collections.Counter)
    for g in games:
        for enemy, c in g["by_enemy"].items():
            by_enemy[enemy] += c
    sleeps = sum((g["sleep"] for g in games), collections.Counter())
    s = dict(
        label=label, games=n, on_time=f"{per_game(lambda g: g.get('on_time', False)):.0%}",
        final_day=round(per_game(lambda g: g.get("day", 0)), 1),
        loadouts=collections.Counter(" + ".join(sorted(g["picks"])) for g in games).most_common(4),
        buys_per_game={k: round(per_game(lambda g: g["buys"][k]), 2) for k in
                       ("rations", "healing pots", "mana pots", "arrows", "lucky coin", "totem of undying")},
        fight_mix={k: f"{v / sum(fight.values()):.0%}" for k, v in fight.most_common()},
        by_enemy={e: {k: f"{v / sum(c.values()):.0%}" for k, v in c.most_common(3)} for e, c in
                  sorted(by_enemy.items(), key=lambda kv: -sum(kv[1].values()))},
        heals_at_hp=f"{np.mean([h for g in games for h in g['heal_hp']]):.0%}" if any(g["heal_hp"] for g in games) else "-",
        sleep_rate=f"{sleeps['yes'] / max(1, sum(sleeps.values())):.0%}",
        sleeps_when_hp_below=f"{np.mean([h for g in games for h in g['sleep_hp']['yes']]):.0%} avg hp when sleeping, "
                             f"{np.mean([h for g in games for h in g['sleep_hp']['no']] or [0]):.0%} when not",
        forge_upgrades_per_game=round(per_game(lambda g: g["forge"]["yes"]), 2),
        final_armour=round(per_game(lambda g: g["final_armour"]), 2),
        final_coins=round(per_game(lambda g: g["final_coins"]), 2),
        final_level=round(per_game(lambda g: g["final_lv"]), 1),
        between_fight_potions=f"{sum(g['between']['yes'] for g in games) / max(1, sum(sum(g['between'].values()) for g in games)):.0%} yes",
    )
    return s


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--kit", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--games", type=int, default=600)
    parser.add_argument("--model", default="best")
    args = parser.parse_args()
    model = MaskablePPO.load(os.path.join(HERE, "models", args.name, args.model))
    env = EldenRingOfTextEnv(kit=args.kit)
    games = [play(model, env, 70_000 + i) for i in range(args.games)]
    wins = [g for g in games if g["outcome"] == "win"]
    out = dict(win_rate=len(wins) / len(games), all=summarise(games, "all games"),
               won=summarise(wins, "won"), lost=summarise([g for g in games if g["outcome"] != "win"], "lost"))
    with open(os.path.join(HERE, "models", args.name, "strategy.json"), "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
