import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import check_api


def response(message):
    body = {"choices": [{"message": message}], "usage": {"total_tokens": 42}}
    return io.BytesIO(json.dumps(body).encode())


class ClientTests(unittest.TestCase):
    @patch.dict(os.environ, LLM_BASE_URL="https://example.invalid/v1",
                LLM_API_KEY="test", LLM_MODEL="test")
    @patch("llm.build_opener")
    def test_tool_response_keeps_call_id(self, opener):
        call = {"id": "t1", "type": "function", "function": {
            "name": "demo_amount", "arguments": '{"order_id":"TEST-7"}'
        }}
        request = opener.return_value.open
        request.side_effect = [response({"tool_calls": [call]}), response({"content": "7341"})]
        with redirect_stdout(io.StringIO()) as output:
            check_api.main()
        self.assertIn("84", output.getvalue())
        payload = json.loads(request.call_args.args[0].data)
        self.assertEqual(payload["messages"][-1]["tool_call_id"], "t1")
