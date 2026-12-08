import socket
from contextlib import suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

from .dashboard_args_contracts import DashboardArgs
from .dashboard_server_contracts import DashboardServerDependencies
from .dashboard_server_dependencies import (
    build_dashboard_server_dependencies_from_legacy_args,
)
from .revision import RevisionInfo
from .runtime_types import (
    MakeHttpHandlerFn,
    NodeHistoryFn,
    SummaryMetricsHistoryFn,
    RenderHtmlFn,
    SendChatFn,
    StateFn,
    ThreadingHttpServerCls,
)


class DashboardHTTPServer(ThreadingHTTPServer):
    def __init__(
        self, server_address: tuple[str, int], handler_cls: type[BaseHTTPRequestHandler]
    ) -> None:
        self._connections: set[socket.socket] = set()
        self._connections_lock = Lock()
        self._closing = False
        super().__init__(server_address, handler_cls)

    def process_request(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        with self._connections_lock:
            if self._closing:
                super().close_request(request)
                return
            self._connections.add(request)
        super().process_request(request, client_address)

    def close_request(self, request: socket.socket) -> None:
        with self._connections_lock:
            self._connections.discard(request)
            super().close_request(request)

    def server_close(self) -> None:
        # Accepted keep-alive sockets can outlive the listener and still poll the old radio session.
        with self._connections_lock:
            self._closing = True
            for connection in self._connections:
                with suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
        super().server_close()


@dataclass(frozen=True)
class DashboardServerParts:
    server: object
    html: str
    handler_cls: object
    bound_host: str
    bound_port: int


def build_dashboard_server(
    *,
    args: DashboardArgs,
    revision_info: RevisionInfo,
    history_enabled: bool,
    state_fn: StateFn,
    node_history_fn: NodeHistoryFn,
    summary_metrics_fn: SummaryMetricsHistoryFn,
    send_chat_fn: SendChatFn,
    render_html_fn: RenderHtmlFn,
    make_http_handler_fn: MakeHttpHandlerFn,
    threading_http_server_cls: ThreadingHttpServerCls,
) -> DashboardServerParts:
    dependencies = build_dashboard_server_dependencies_from_legacy_args(
        args=args,
        revision_info=revision_info,
        history_enabled=history_enabled,
        state_fn=state_fn,
        node_history_fn=node_history_fn,
        summary_metrics_fn=summary_metrics_fn,
        send_chat_fn=send_chat_fn,
        render_html_fn=render_html_fn,
        make_http_handler_fn=make_http_handler_fn,
        threading_http_server_cls=threading_http_server_cls,
    )
    return build_dashboard_server_with_dependencies(dependencies=dependencies)


def build_dashboard_server_with_dependencies(
    *,
    dependencies: DashboardServerDependencies,
) -> DashboardServerParts:
    html = dependencies.render_html_fn(
        refresh_ms=dependencies.args.refresh_ms,
        packet_limit=dependencies.args.packet_limit,
        show_secrets=dependencies.args.show_secrets,
        history_enabled=dependencies.history_enabled,
        history_max_rows=dependencies.args.history_max_rows,
        history_retention_days=dependencies.args.history_retention_days,
        node_history_hours=dependencies.args.node_history_hours,
        node_history_max_points=dependencies.args.node_history_max_points,
        reset_ticker_scale_on_restart=bool(
            getattr(dependencies.args, "reset_ticker_scale_on_restart", True)
        ),
        debug_mode=bool(getattr(dependencies.args, "debug_mode", False)),
        revision_label=dependencies.revision_info.label,
        revision_title=dependencies.revision_info.title,
    )
    handler_cls = dependencies.make_http_handler_fn(
        html,
        dependencies.state_fn,
        node_history_fn=dependencies.node_history_fn,
        summary_metrics_fn=dependencies.summary_metrics_fn,
        send_chat_fn=dependencies.send_chat_fn,
    )
    server = dependencies.threading_http_server_cls(
        (dependencies.args.http_host, dependencies.args.http_port),
        handler_cls,
    )
    bound_host, bound_port = server.server_address[:2]
    return DashboardServerParts(
        server=server,
        html=html,
        handler_cls=handler_cls,
        bound_host=str(bound_host),
        bound_port=int(bound_port),
    )
