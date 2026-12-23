#!/usr/bin/python3
"""Check MeTube's initial Socket.IO queue snapshot."""

import json
import sys
import threading

import socketio


def main():
    client = socketio.Client(reconnection=False, request_timeout=5)
    received = threading.Event()
    result = []

    @client.on("all")
    def on_all(payload):
        result.append(payload)
        received.set()

    try:
        client.connect("http://127.0.0.1:8081", transports=["polling"], wait_timeout=5)
        if not received.wait(5):
            raise ValueError("no queue snapshot received")
        snapshot = json.loads(result[0])
        if not isinstance(snapshot, list) or len(snapshot) != 2 or not isinstance(snapshot[0], list):
            raise ValueError("invalid queue snapshot")
        for item in snapshot[0]:
            if (
                not isinstance(item, list)
                or len(item) != 2
                or not isinstance(item[1], dict)
                or not isinstance(item[1].get("status"), str)
            ):
                raise ValueError("invalid queue entry")
            if item[1]["status"] != "pending":
                print("MeTube queue contains active or scheduled downloads")
                return 1
        return 0
    except (socketio.exceptions.SocketIOError, OSError, ValueError, TypeError) as exc:
        print(f"Cannot read MeTube queue: {exc}", file=sys.stderr)
        return 1
    finally:
        if client.connected:
            client.disconnect()


if __name__ == "__main__":
    sys.exit(main())
