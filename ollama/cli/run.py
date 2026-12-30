#!/usr/bin/env python3
"""Start the local agent workspace: python3 -m cli.run (Ctrl+C stops owned services)."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import webbrowser

from project_paths import PROJECT_ROOT
ROOT = PROJECT_ROOT


def fetch_json(url):
    with urllib.request.urlopen(url, timeout=2) as response:
        return json.load(response)


def port_available(port):
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def wait_ready(url, process, timeout=30, json_response=False):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f'Service exited with code {process.returncode}. See its output above.')
        try:
            if json_response:
                return fetch_json(url)
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, ValueError):
            time.sleep(.25)
    raise RuntimeError(f'Service did not become ready: {url}')


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == 'posix':
        os.killpg(process.pid, signal.SIGTERM)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait(timeout=5)


def python_interpreter():
    virtual = ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    return str(virtual) if virtual.is_file() else sys.executable


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', choices=['web', 'rating', 'index'], default='web',
                        help='web: start webpages (default); rating: terminal rating chat; index: update hybrid index')
    parser.add_argument('--project',help='Configured project name to index (index mode only)')
    parser.add_argument('--agent-port', type=int, default=8767)
    parser.add_argument('--ratebook-port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true', help='Do not open the agent page automatically')
    args = parser.parse_args(argv)
    ports = (args.agent_port, args.ratebook_port)
    if any(not 1 <= port <= 65535 for port in ports) or len(set(ports)) != 2:
        parser.error('Choose two different ports between 1 and 65535.')
    processes = []
    def start(command):
        process = subprocess.Popen(command, cwd=ROOT, start_new_session=(os.name == 'posix'))
        processes.append(process)
        return process
    try:
        interpreter = python_interpreter()
        imports = ('import ollama, chromadb; import cli.rag_cli' if args.mode=='index' else
                   'import langgraph.graph, ollama, mcp; import assistant.rating_agent'
                   if args.mode == 'rating' else
                   'import langgraph.graph, ollama, mcp, chromadb, psycopg2; import legacy.mcp_agent_web')
        check = subprocess.run([interpreter, '-c', imports], cwd=ROOT,
            capture_output=True, text=True)
        if check.returncode:
            raise RuntimeError('Install project dependencies with .venv/bin/python -m pip install -r requirements.txt. Python environment: ' + interpreter + '\n' + check.stderr.strip())
        for port in ports if args.mode == 'web' else ():
            if not port_available(port):
                raise RuntimeError(f'Port {port} is already in use. Stop the existing web app or choose another port.')
        host = os.environ.get('OLLAMA_HOST', 'http://localhost:11434').rstrip('/')
        if '://' not in host:
            host = 'http://' + host
        try:
            tags = fetch_json(host + '/api/tags')
            print('Using existing Ollama service.', flush=True)
        except (OSError, ValueError):
            parsed = urlsplit(host)
            if parsed.hostname not in {'localhost', '127.0.0.1', '::1'}:
                raise RuntimeError(f'Cannot reach configured Ollama server: {host}')
            binary = shutil.which('ollama')
            if not binary:
                raise RuntimeError('Ollama is not running and the ollama command was not found. Install/start Ollama first.')
            print('Starting Ollama…', flush=True)
            process = start([binary, 'serve'])
            tags = wait_ready(host + '/api/tags', process, json_response=True)
        if args.mode=='index':
            from rag.config import load_config
            model=load_config().embedding_model
        else:
            from rag.config import load_config
            model = os.environ.get('OLLAMA_MODEL', load_config().general_model)
        models = {entry.get('name') for entry in tags.get('models', [])}
        if model not in models and model + ':latest' not in models:
            raise RuntimeError(f'Model {model} is not installed. Run: ollama pull {model}')
        if args.mode=='index':
            command=[interpreter,'-m','cli.rag_cli','index']
            if args.project:command+=['--project',args.project]
            return subprocess.run(command,cwd=ROOT).returncode
        if args.mode == 'rating':
            print('Starting rating/tutorial chat. Type exit to quit.', flush=True)
            # Inherit terminal input/output so the interactive agent can read questions.
            return subprocess.run([interpreter, '-m', 'assistant.rating_agent'], cwd=ROOT).returncode
        agent_url = f'http://127.0.0.1:{args.agent_port}'
        ratebook_url = f'http://127.0.0.1:{args.ratebook_port}'
        agent = start([interpreter, '-m', 'legacy.mcp_agent_web', '--port', str(args.agent_port)])
        ratebook = start([interpreter, '-m', 'legacy.ratebook_web', '--port', str(args.ratebook_port)])
        wait_ready(agent_url, agent)
        wait_ready(ratebook_url, ratebook)
        print(f'\nAgent chat:    {agent_url}\nRatebook desk: {ratebook_url}\n'
              'MCP starts automatically when the agent connects. Uses your existing database and integrations.\n'
              'Press Ctrl+C here to stop services started by this launcher.\n', flush=True)
        if not args.no_browser:
            webbrowser.open(agent_url)
        while True:
            for process in processes:
                if process.poll() is not None:
                    raise RuntimeError(f'A service stopped (exit {process.returncode}). See output above.')
            time.sleep(.5)
    except KeyboardInterrupt:
        print('\nStopping workspace…', flush=True)
        return 0
    except (OSError, RuntimeError) as exc:
        print(f'Cannot run workspace: {exc}', file=sys.stderr)
        return 1
    finally:
        for process in reversed(processes):
            try:
                stop_process(process)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f'Could not fully stop process {process.pid}: {exc}', file=sys.stderr)


if __name__ == '__main__':
    sys.exit(main())
