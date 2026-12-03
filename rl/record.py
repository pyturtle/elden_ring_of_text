"""Play a trained agent greedily, save replays for the web page and stats on what it decided.

    python record.py --name kit --kit --games 1000
"""
import argparse
import collections
import json
import os
import random
import threading

import numpy as np
from sb3_contrib import MaskablePPO

import game_env
from game_env import ACTION_NAMES, ENEMIES, KINDS, EldenRingOfTextEnv

HERE = os.path.dirname(os.path.abspath(__file__))
REPLAY_DIR = os.path.join(HERE, "..", "replays")
ENEMY0 = len(KINDS) + 26  # where the enemy one-hot starts in the observation


class _Feeder:
    """Stands in for a game controller: types the recorded answers back in, in order."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.outcome = None

    def input(self, prompt):
        p = str(prompt).lower()
        if "try your luck again" in p:
            self.outcome = "win"
        elif "try again" in p:
            self.outcome = "dead"
        return self.answers.pop(0)


def verify(seed, answers):
    """Re-run the game from just the seed and answers; True if it ends the same way with every answer used."""
    feeder = _Feeder(answers)

    def run():
        random.seed(seed)
        try:
            exec(game_env._CODE, {"__name__": "__main__", "__file__": game_env.MAIN})
        except SystemExit:
            pass

    thread = threading.Thread(target=run, daemon=True)
    thread.game = feeder
    thread.start()
    thread.join(60)
    return feeder.outcome, not feeder.answers


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--kit", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--games", type=int, default=1000)
    parser.add_argument("--model", default="best")
    args = parser.parse_args()

    model = MaskablePPO.load(os.path.join(HERE, "models", args.name, args.model))
    env = EldenRingOfTextEnv(kit=args.kit, record=True)
    counts = collections.defaultdict(collections.Counter)
    ends, best_win, best_loss = [], None, None
    for game in range(args.games):
        obs, _ = env.reset(seed=50_000 + game)
        while True:
            kind = KINDS[int(np.argmax(obs[:len(KINDS)]))]
            action, _ = model.predict(obs, action_masks=env.action_masks(), deterministic=True)
            name = ACTION_NAMES[int(action)]
            counts[kind][name] += 1
            if kind == "fight":
                enemy = ENEMIES[int(np.argmax(obs[ENEMY0:ENEMY0 + len(ENEMIES)]))]
                counts[f"fight vs {enemy}"][name] += 1
                band = "hp<34%" if obs[len(KINDS)] < 0.34 else "hp 34-67%" if obs[len(KINDS)] < 0.67 else "hp>67%"
                counts[f"fight at {band}"][name] += 1
            obs, _, term, trunc, info = env.step(action)
            if term or trunc:
                end = info["episode_end"]
                break
        ends.append({k: v for k, v in end.items() if k != "answers"})
        if end["outcome"] == "win" and (best_win is None or end["on_time"] and not best_win["on_time"]):
            best_win = end
        elif end["outcome"] != "win" and (best_loss is None or end["best_distance"] > best_loss["best_distance"]):
            best_loss = end

    wins = sum(e["outcome"] == "win" for e in ends)
    reach = lambda d: sum(e["outcome"] == "win" or e["best_distance"] >= d for e in ends) / len(ends)
    summary = dict(name=args.name, kit=args.kit, games=len(ends), win_rate=wins / len(ends),
                   on_time_rate=sum(e.get("on_time", False) for e in ends) / len(ends),
                   reach_caverns=reach(165), reach_highlands=reach(255), reach_dragon=reach(285))
    print(json.dumps(summary))
    with open(os.path.join(HERE, "models", args.name, "decisions.json"), "w") as f:
        json.dump(dict(summary=summary, decisions={k: dict(v) for k, v in counts.items()}, games=ends), f)

    os.makedirs(REPLAY_DIR, exist_ok=True)
    for label, end in (("win", best_win), ("best-loss", best_loss)):
        if end is None:
            continue
        outcome, all_used = verify(end["seed"], end["answers"])
        print(f"{label}: seed {end['seed']}, {len(end['answers'])} answers, distance {end['best_distance']}, "
              f"day {end.get('day')}, replay check -> {outcome} (all answers used: {all_used})")
        if outcome != end["outcome"] or not all_used:
            print("  replay does not reproduce the game; not saving it")
            continue
        path = os.path.join(REPLAY_DIR, f"{args.name}-{label}.json")
        with open(path, "w") as f:
            json.dump(dict(agent=args.name, kit=args.kit, outcome=end["outcome"], seed=end["seed"],
                           day=end.get("day"), level=end.get("lv"), answers=end["answers"]), f)
        print(f"  saved {os.path.relpath(path, os.path.join(HERE, '..'))}")


if __name__ == "__main__":
    main()
