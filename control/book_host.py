"""Start the optional book worker with operator-provided environment credentials."""
import argparse
import os
import sys

def provider_environment():
    env = os.environ.copy()
    direct = env.get("MINIMAX_API_KEY", "").strip()
    proxy = env.get("CODE_CRAWL_LLM_PROXY_URL", "").strip()
    if not direct and not (proxy and env.get("LLM_PROXY_AUTH_TOKEN") and env.get("CODE_CRAWL_MINIMAX_IMAGE_API_KEY")):
        raise RuntimeError("Set MINIMAX_API_KEY, or a text proxy URL/token and a separate image key.")
    return env

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    env = provider_environment()
    os.execve(sys.executable, [sys.executable, "-m", "control.book_worker", "--config", args.config], env)

if __name__ == "__main__": main()
