"""Run a business tool with a JSON request on standard input."""
import json
import sys

from . import dispatch


def main():
    try:
        request = json.load(sys.stdin)
    except ValueError:
        print(json.dumps({"success": False, "data": None, "message": "请求必须是 JSON"}))
        return 2
    response = dispatch(request)
    print(json.dumps(response, ensure_ascii=False, indent=2))
    return 0 if response["success"] else 2


if __name__ == "__main__":
    sys.exit(main())
