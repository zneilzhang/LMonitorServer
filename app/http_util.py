"""JSON 响应直出（性能优化）。

FastAPI 默认对返回值执行 `jsonable_encoder`（逐层递归拷贝类型）再交给
JSONResponse 序列化，大快照类响应（/api/live、/api/servers、历史曲线）
在这一步耗时可达总响应时间的一半。接口返回的都是 dict/list/基础类型，
直接 json.dumps 与默认序列化结果完全等价（同样的 ensure_ascii=False、
紧凑分隔符、allow_nan=False），因此热路径改为返回 Response 跳过编码器。

约束：
- 只用标准库，不引入新依赖；
- 不改变任何字段、状态码与响应头语义（安全头仍由中间件统一补）；
- 非有限浮点（NaN/Inf）与默认行为一致会抛 ValueError（由上层按 500 处理）。
"""
import json

from starlette.responses import Response


def json_response(payload, status_code=200, headers=None):
    """dict/list -> application/json Response，跳过 FastAPI 的 jsonable_encoder。"""
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")
    return Response(content=body, status_code=status_code,
                    media_type="application/json", headers=headers)
