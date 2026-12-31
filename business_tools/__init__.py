"""Callable report tools for the assistant's ability layer."""
from .tools import abnormal_aggregate, history_compare, indicator_interpret, report_extract

FUNCTIONS = {function.__name__: function for function in
             (report_extract, indicator_interpret, abnormal_aggregate, history_compare)}


def dispatch(request):
    """Handle the design document's task_type/params/session_id envelope."""
    try:
        function = FUNCTIONS[request["task_type"]]
        return {"success": True, "data": function(**request["params"]), "message": ""}
    except KeyError:
        return {"success": False, "data": None, "message": "检查任务名称和参数字段"}
    except OSError:
        return {"success": False, "data": None, "message": "无法读取报告，请检查文件格式或手动补录"}
    except (ValueError, TypeError, RuntimeError) as exc:
        return {"success": False, "data": None, "message": str(exc)}
