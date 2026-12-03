"""Train a MaskablePPO agent on the real game.

    python train.py --name kit --kit --steps 20000000
    python train.py --name nokit --no-kit --steps 20000000
    tensorboard --logdir runs
"""
import argparse
import collections
import json
import os
import time
from functools import partial

import numpy as np
import torch
from sb3_contrib import MaskablePPO
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.vec_env import SubprocVecEnv, VecMonitor

from game_env import EldenRingOfTextEnv

HERE = os.path.dirname(os.path.abspath(__file__))
# Half the training games start at the beginning; the rest use the game's own stage skips so the
# agent sees late-game fights (like the dragon) long before it can reach them on its own.
CURRICULUM = (("full", 0.5), ("stage2", 0.2), ("stage3", 0.3))


def make_env(kit, start_mix):
    return EldenRingOfTextEnv(kit=kit, start_mix=start_mix)


def evaluate(model, env, episodes, seed):
    """Greedy play of full games from the start. Each env plays an equal share so short games aren't favoured."""
    quota = episodes // env.num_envs
    done_per_env = [0] * env.num_envs
    ends = []
    env.seed(seed)
    obs = env.reset()
    while min(done_per_env) < quota:
        masks = np.stack(env.env_method("action_masks"))
        actions, _ = model.predict(obs, action_masks=masks, deterministic=True)
        obs, _, dones, infos = env.step(actions)
        for i, (done, info) in enumerate(zip(dones, infos)):
            if done and done_per_env[i] < quota:
                done_per_env[i] += 1
                ends.append(info["episode_end"])
    reach = lambda d: float(np.mean([e["outcome"] == "win" or e["best_distance"] >= d for e in ends]))
    return dict(win_rate=float(np.mean([e["outcome"] == "win" for e in ends])),
                on_time_rate=float(np.mean([e.get("on_time", False) for e in ends])),
                reach_caverns=reach(165), reach_highlands=reach(255), reach_dragon=reach(285),
                mean_distance=float(np.mean([e["best_distance"] for e in ends])), games=len(ends))


class Progress(BaseCallback):
    """Logs rolling training outcomes per start type, and runs a fixed greedy evaluation periodically."""

    def __init__(self, eval_env, eval_every, eval_games, out_dir):
        super().__init__()
        self.eval_env, self.eval_every, self.eval_games, self.out_dir = eval_env, eval_every, eval_games, out_dir
        self.recent = collections.defaultdict(lambda: collections.deque(maxlen=1000))
        self.next_eval = 0
        self.best = None
        self.started = time.time()

    def _on_step(self):
        for info in self.locals["infos"]:
            if "episode_end" in info:
                e = info["episode_end"]
                self.recent[e["start"]].append((e["outcome"] == "win", e["best_distance"]))
        if self.num_timesteps >= self.next_eval:
            self.next_eval += self.eval_every
            self._evaluate()
        return True

    def _on_rollout_end(self):
        for start, games in self.recent.items():
            self.logger.record(f"train/{start}_win_rate", np.mean([w for w, _ in games]))
            self.logger.record(f"train/{start}_distance", np.mean([d for _, d in games]))

    def _evaluate(self):
        stats = evaluate(self.model, self.eval_env, self.eval_games, seed=12345)
        for k, v in stats.items():
            self.logger.record(f"eval/{k}", v)
        stats.update(steps=self.num_timesteps, minutes=round((time.time() - self.started) / 60, 1))
        with open(os.path.join(self.out_dir, "eval.jsonl"), "a") as f:
            f.write(json.dumps(stats) + "\n")
        print(json.dumps(stats), flush=True)
        self.model.save(os.path.join(self.out_dir, "latest"))
        score = (stats["on_time_rate"], stats["win_rate"], stats["mean_distance"])
        if self.best is None or score > self.best:
            self.best = score
            self.model.save(os.path.join(self.out_dir, "best"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--kit", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--steps", type=int, default=20_000_000)
    parser.add_argument("--envs", type=int, default=8)
    parser.add_argument("--eval-every", type=int, default=250_000)
    parser.add_argument("--eval-games", type=int, default=800)
    parser.add_argument("--torch-threads", type=int, default=2)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    torch.set_num_threads(args.torch_threads)
    out_dir = os.path.join(HERE, "models", args.name)
    os.makedirs(out_dir, exist_ok=True)
    train_env = VecMonitor(SubprocVecEnv([partial(make_env, args.kit, CURRICULUM)] * args.envs))
    eval_env = SubprocVecEnv([partial(make_env, args.kit, (("full", 1.0),))] * args.envs)

    model = MaskablePPO(
        "MlpPolicy", train_env, seed=args.seed, verbose=0,
        n_steps=512, batch_size=1024, n_epochs=5, learning_rate=3e-4,
        gamma=0.997, gae_lambda=0.95, clip_range=0.2, ent_coef=0.01, vf_coef=0.5,
        policy_kwargs=dict(net_arch=dict(pi=[256, 256], vf=[256, 256])),
        tensorboard_log=os.path.join(HERE, "runs"),
    )
    callback = Progress(eval_env, args.eval_every, args.eval_games, out_dir)
    model.learn(total_timesteps=args.steps, callback=callback, tb_log_name=args.name)
    callback._evaluate()
    train_env.close()
    eval_env.close()


if __name__ == "__main__":
    main()
