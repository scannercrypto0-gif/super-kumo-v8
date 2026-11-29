"""Serve verified detached research results as a read-only MCP resource."""
import argparse
import json
import sys
from pathlib import Path

from tools import atlas_018_research_tick as research
from tools.atlas_mcp_pilot import MCPServer, MAX_LINE_BYTES, watchdog

URI = "atlas://research/018/results"
RESOURCE = {
    "uri": URI, "name": "ATLAS detached research results", "mimeType": "application/json",
    "description": "Verified immutable job receipts and their admitted scope expiry.",
}


class ResearchMCP(MCPServer):
    def __init__(self, manifest, pin, output, clock=None):
        super().__init__(None, clock=clock)
        self.manifest, self.pin, self.output = manifest, pin, output

    def current_view(self):
        try:
            wall, mono = self.clock()
            last_wall, last_mono = self._last_clock
            base_wall, base_mono = self._anchor
            if (type(wall) is not int or type(mono) is not int
                    or wall < last_wall or mono < last_mono
                    or abs((wall - base_wall) - (mono - base_mono) // 1_000_000) > 5000):
                self._clock_poisoned = True
            self._last_clock = (wall, mono)
            if self._clock_poisoned:
                raise ValueError("clock drift")
            data = research.report(self.manifest, self.pin, self.output)
            for result in data["results"]:
                result["scope_status"] = "STALE" if wall >= result["valid_until_ms"] else "WITHIN_SCOPE"
            if not data["results"]:
                status = "STALE" if wall >= data["scope_valid_until_ms"] else "WAIT_NO_VERIFIED_RESULTS"
            elif any(r["scope_status"] == "STALE" for r in data["results"]):
                status = "STALE"
            else:
                status = "VERIFIED_RESULTS_AVAILABLE"
            return dict(data, status=status)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return dict(status="UNKNOWN", reason="EVIDENCE_UNAVAILABLE",
                        completed=None, results=[], orders=0, trading_authority="NONE")

    def dispatch(self, request):
        response = super().dispatch(request)
        if response is not None and "result" in response:
            method = request.get("method")
            if method == "resources/list":
                response["result"]["resources"] = [RESOURCE]
            elif method == "tools/list":
                response["result"]["tools"] = []
            elif method in {"initialize", "server/discover"}:
                response["result"]["capabilities"] = {"resources": {}}
        return response

    def call_tool(self, request_id, params, modern):
        return self.error(request_id, -32602, "Tools are unavailable")

    def read_resource(self, request_id, params, modern):
        if params.get("uri") != URI or set(params) - {"uri", "_meta"}:
            return self.error(request_id, -32602, "Resource not found")
        data = self.current_view()
        contents = [{"uri": URI, "mimeType": "application/json",
                     "text": json.dumps(data, sort_keys=True, separators=(",", ":"))}]
        return self.result(request_id, {"contents": contents, "ttlMs": 0,
                                        "cacheScope": "private"}, modern=modern)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    server = ResearchMCP(args.manifest, args.manifest_sha256, args.output)
    while raw := sys.stdin.buffer.readline(MAX_LINE_BYTES + 1):
        if len(raw) > MAX_LINE_BYTES:
            print(json.dumps(server.error(None, -32700, "Request exceeds size bound")), flush=True)
            break
        try:
            request = json.loads(raw, object_pairs_hook=watchdog.unique_pairs)
            response = server.dispatch(request)
        except (ValueError, TypeError):
            response = server.error(None, -32700, "Invalid JSON-RPC message")
        if response is not None:
            print(json.dumps(response, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
