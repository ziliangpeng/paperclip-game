"""Transport checks for the browser harness, without Chrome or a game server."""

from collections import deque
import json
import socket
import struct
import unittest
from unittest.mock import Mock

from browser_m1 import WebSocket


class WebSocketTest(unittest.TestCase):
    def test_receive_reassembles_a_split_frame_and_keeps_the_next_frame(self):
        event = {"method": "Network.eventSourceMessageReceived", "params": {"data": "x" * 1300}}
        reply = {"id": 8, "result": {}}
        payload = json.dumps(event).encode()
        header = b"\x81\x7e" + struct.pack("!H", len(payload))
        reply_payload = json.dumps(reply).encode()
        reply_frame = bytes([0x81, len(reply_payload)]) + reply_payload

        # Split the header and payload across reads. The final read also
        # carries the pending command reply, which must remain buffered.
        connection = Mock(spec=socket.socket)
        connection.recv.side_effect = [
            header[:1],
            header[1:3],
            header[3:] + payload[:739],
            payload[739:1020],
            payload[1020:] + reply_frame,
        ]
        websocket = WebSocket.__new__(WebSocket)
        websocket.socket = connection
        websocket.buffer = bytearray()
        websocket._raw_reads = deque(maxlen=16)
        websocket._expected_command_id = None
        websocket._expected_method = None
        websocket._command_started_monotonic = None

        self.assertEqual(websocket.receive(), event)
        self.assertEqual(websocket.receive(), reply)
        self.assertEqual(connection.recv.call_count, 5)


if __name__ == "__main__":
    unittest.main()
