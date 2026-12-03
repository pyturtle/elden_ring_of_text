// Runs the unmodified Python game with Pyodide. input() and time.sleep() block this
// worker with Atomics.wait, which needs the page to be cross-origin isolated
// (coi-serviceworker.js takes care of that on GitHub Pages).
importScripts("https://cdn.jsdelivr.net/pyodide/v0.26.4/full/pyodide.js");

const GAME_DIR = "../text_based_game/";
const GAME_FILES = ["main.py", "functions.py", "classes.py", "images.py"];

// colorama only emits plain ANSI codes off Windows, and xterm.js understands those directly.
const COLORAMA = `
class Fore:
    BLACK = "\\x1b[30m"
    RED = "\\x1b[31m"
    GREEN = "\\x1b[32m"
    YELLOW = "\\x1b[33m"
    BLUE = "\\x1b[34m"
    MAGENTA = "\\x1b[35m"
    CYAN = "\\x1b[36m"
    WHITE = "\\x1b[37m"
    RESET = "\\x1b[39m"

def init(*args, **kwargs):
    pass
`;

const BOOT = `
import builtins, os, runpy, sys, time
from terminal import read_line, sleep_ms, replay_json

def _input(prompt=""):
    sys.stdout.write(str(prompt))
    sys.stdout.flush()
    return read_line()

def _sleep(seconds):
    sys.stdout.flush()
    sleep_ms(seconds * 1000)

def _system(command):
    # The game only shells out to clear the screen.
    if command in ("clear", "cls"):
        sys.stdout.write("\\x1b[2J\\x1b[3J\\x1b[H")
        sys.stdout.flush()
        return 0
    return 1

if replay_json:
    # Watching a recorded game: same seed + same typed answers = the exact same playthrough.
    import json, random
    replay = json.loads(replay_json)
    random.seed(replay["seed"])
    answers = iter(replay["answers"])

    def _input(prompt=""):
        sys.stdout.write(str(prompt))
        _sleep(0.6)
        answer = next(answers)
        for ch in answer:
            sys.stdout.write(ch)
            _sleep(0.08)
        sys.stdout.write("\\n")
        _sleep(0.3)
        return answer

builtins.input = _input
builtins.exit = sys.exit
time.sleep = _sleep
os.system = _system
sys.path.insert(0, "/game")
os.chdir("/game")
runpy.run_path("/game/main.py", run_name="__main__")
`;

// Shared with the page: ctl[0] = input ready flag, ctl[1] = input length,
// ctl[2] = always 0 (something to wait on for sleep), ctl[3] = game speed in percent. Input bytes follow.
let ctl;
let inputBytes;

function readLine() {
  Atomics.store(ctl, 0, 0);
  postMessage({ type: "input" });
  Atomics.wait(ctl, 0, 0);
  return new TextDecoder().decode(inputBytes.slice(0, ctl[1]));
}

function sleepMs(ms) {
  Atomics.wait(ctl, 2, 0, Math.max(0, ms) * 100 / (Atomics.load(ctl, 3) || 100));
}

function streamTo(type) {
  const decoder = new TextDecoder();
  return (bytes) => {
    postMessage({ type, text: decoder.decode(bytes, { stream: true }) });
    return bytes.length;
  };
}

async function run(replayName) {
  let replayJson = "";
  if (replayName) {
    const response = await fetch(`../replays/${replayName}.json`, { cache: "no-cache" });
    if (!response.ok) throw new Error(`Couldn't load replay "${replayName}" (HTTP ${response.status})`);
    replayJson = await response.text();
  }
  const pyodide = await loadPyodide();
  pyodide.setStdout({ write: streamTo("out"), isatty: true });
  pyodide.setStderr({ write: streamTo("err"), isatty: true });

  pyodide.FS.mkdirTree("/game");
  for (const name of GAME_FILES) {
    const response = await fetch(GAME_DIR + name, { cache: "no-cache" });
    if (!response.ok) throw new Error(`Couldn't load ${name} (HTTP ${response.status})`);
    pyodide.FS.writeFile("/game/" + name, await response.text());
  }
  pyodide.FS.writeFile("/game/colorama.py", COLORAMA);
  pyodide.registerJsModule("terminal", { read_line: readLine, sleep_ms: sleepMs, replay_json: replayJson });

  postMessage({ type: "ready" });
  try {
    pyodide.runPython(BOOT);
  } catch (err) {
    // exit() at the end of the game raises SystemExit; anything else is a real crash.
    if (err.type !== "SystemExit") throw err;
  }
  postMessage({ type: "exit" });
}

onmessage = (event) => {
  const { shared, replay } = event.data;
  ctl = new Int32Array(shared, 0, 4);
  inputBytes = new Uint8Array(shared, 16);
  run(replay).catch((err) => postMessage({ type: "crash", text: String(err) }));
};
