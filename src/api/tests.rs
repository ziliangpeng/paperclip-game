use super::*;
use crate::game::amount::{Amount, IntegralAmount, MAX_CANONICAL_BYTES, NonNegativeAmount};
use crate::game::rng::GameRng;
use crate::game::state::GameState;
use crate::health::PersistenceFailure;
use crate::runtime::{CommandTestGate, MonotonicClock, RuntimeHandle};
use crate::snapshot::Snapshot;
use serde_json::{Value, json};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::{Notify, oneshot};
use tokio::task::JoinHandle;
use tokio::time::timeout;

const TEST_TIMEOUT: Duration = Duration::from_secs(5);

struct TestClock {
    now: Mutex<Instant>,
    wake: Notify,
}

impl TestClock {
    fn new() -> Self {
        Self {
            now: Mutex::new(Instant::now()),
            wake: Notify::new(),
        }
    }

    fn advance(&self, amount: Duration) {
        let mut now = self.now.lock().unwrap();
        *now = now.checked_add(amount).unwrap();
        drop(now);
        self.wake.notify_one();
    }
}

impl MonotonicClock for Arc<TestClock> {
    fn now(&self) -> Instant {
        *self.now.lock().unwrap()
    }

    fn wait_until(&self, _deadline: Instant) -> Pin<Box<dyn Future<Output = ()> + Send + '_>> {
        Box::pin(self.wake.notified())
    }
}

struct TestServer {
    address: SocketAddr,
    handle: RuntimeHandle,
    state: ApiState,
    shutdown: Option<oneshot::Sender<()>>,
    shutdown_requested: Option<oneshot::Receiver<()>>,
    task: JoinHandle<Result<(), ServerError>>,
}

impl TestServer {
    fn start(state: GameState, gate: Arc<CommandTestGate>, clock: Arc<TestClock>) -> Self {
        Self::start_with_health(
            state,
            gate,
            clock,
            PersistenceHealth::unconfigured_for_testing(Duration::from_secs(30)),
        )
    }

    fn start_with_health(
        state: GameState,
        gate: Arc<CommandTestGate>,
        clock: Arc<TestClock>,
        health: PersistenceHealth,
    ) -> Self {
        let runtime = GameRuntime::start_with_test_gate(clock, state, gate).unwrap();
        let handle = runtime.handle();
        let state = ApiState::new(handle.clone(), health);
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let address = listener.local_addr().unwrap();
        let listener = TcpListener::from_std(listener).unwrap();
        let (shutdown, stopped) = oneshot::channel();
        let (shutdown_requested, observing_shutdown) = oneshot::channel();
        let task = tokio::spawn(serve_with_state(
            listener,
            runtime,
            state.clone(),
            async {
                let _ = stopped.await;
            },
            Some(shutdown_requested),
        ));
        Self {
            address,
            handle,
            state,
            shutdown: Some(shutdown),
            shutdown_requested: Some(observing_shutdown),
            task,
        }
    }

    fn initiate_shutdown(&mut self) {
        let _ = self.shutdown.take().unwrap().send(());
    }

    async fn wait_shutdown_requested(&mut self) {
        timeout(TEST_TIMEOUT, self.shutdown_requested.take().unwrap())
            .await
            .expect("production serve requests runtime shutdown")
            .expect("shutdown observation channel remains available");
    }

    async fn wait_stopped(self) {
        timeout(TEST_TIMEOUT, self.task)
            .await
            .expect("server stops within bound")
            .expect("server task does not panic")
            .expect("runtime, drain, publication and listener stop cleanly");
    }

    async fn stop(mut self) {
        self.initiate_shutdown();
        self.wait_stopped().await;
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct HttpResponse {
    status: u16,
    body: Vec<u8>,
}

impl HttpResponse {
    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap()
    }
}

fn blocking_request(address: SocketAddr, method: &str, path: &str, body: &[u8]) -> HttpResponse {
    let mut stream = TcpStream::connect_timeout(&address, TEST_TIMEOUT).unwrap();
    stream.set_read_timeout(Some(TEST_TIMEOUT)).unwrap();
    stream.set_write_timeout(Some(TEST_TIMEOUT)).unwrap();
    write!(
        stream,
        "{method} {path} HTTP/1.1\r\nHost: {address}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    )
    .unwrap();
    stream.write_all(body).unwrap();
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).unwrap();
    let split = raw
        .windows(4)
        .position(|window| window == b"\r\n\r\n")
        .unwrap();
    let headers = std::str::from_utf8(&raw[..split]).unwrap();
    let status = headers
        .split("\r\n")
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|code| code.parse().ok())
        .unwrap();
    HttpResponse {
        status,
        body: raw[split + 4..].to_vec(),
    }
}

fn connect_active_stream(address: SocketAddr, last_event_id: Option<&str>) -> TcpStream {
    let mut stream = TcpStream::connect_timeout(&address, TEST_TIMEOUT).unwrap();
    stream.set_read_timeout(Some(TEST_TIMEOUT)).unwrap();
    stream.set_write_timeout(Some(TEST_TIMEOUT)).unwrap();
    let last = last_event_id
        .map(|value| format!("Last-Event-ID: {value}\r\n"))
        .unwrap_or_default();
    write!(
        stream,
        "GET /api/game/stream HTTP/1.1\r\nHost: {address}\r\nAccept: text/event-stream\r\n{last}\r\n"
    )
    .unwrap();
    let mut headers = Vec::new();
    let mut byte = [0_u8; 1];
    while headers.len() < 16 * 1024 && !headers.ends_with(b"\r\n\r\n") {
        stream.read_exact(&mut byte).unwrap();
        headers.push(byte[0]);
    }
    assert!(headers.ends_with(b"\r\n\r\n"));
    assert!(
        String::from_utf8(headers)
            .unwrap()
            .starts_with("HTTP/1.1 200 OK\r\n")
    );
    stream
}

async fn request(
    address: SocketAddr,
    method: &'static str,
    path: &'static str,
    body: Vec<u8>,
) -> HttpResponse {
    tokio::task::spawn_blocking(move || blocking_request(address, method, path, &body))
        .await
        .unwrap()
}

async fn get(address: SocketAddr) -> HttpResponse {
    request(address, "GET", "/api/game/view", Vec::new()).await
}

async fn post(address: SocketAddr, body: Vec<u8>) -> HttpResponse {
    request(address, "POST", "/api/game/commands", body).await
}

fn command(id: &str) -> Vec<u8> {
    serde_json::to_vec(&json!({
        "command_id": id,
        "type": "make_paperclip",
        "arguments": {}
    }))
    .unwrap()
}

fn conflict(id: &str) -> Vec<u8> {
    serde_json::to_vec(&json!({
        "command_id": id,
        "type": "unsupported_future_action",
        "arguments": {}
    }))
    .unwrap()
}

fn state_with_wire(wire: &str) -> GameState {
    let mut state = GameState::fresh(GameRng::from_test_seed([7_u8; 32]));
    state.pro.wire = Amount::parse(wire).unwrap().nonnegative().unwrap();
    state
}

fn fixture() -> (TestServer, Arc<CommandTestGate>, Arc<TestClock>) {
    let gate = Arc::new(CommandTestGate::default());
    let clock = Arc::new(TestClock::new());
    let server = TestServer::start(state_with_wire("2"), Arc::clone(&gate), Arc::clone(&clock));
    (server, gate, clock)
}

async fn wait_for_registration(state: &ApiState, expected: usize) {
    timeout(TEST_TIMEOUT, async {
        while state.retry.registered_count() < expected || state.retry.tracked_count() < expected {
            tokio::task::yield_now().await;
        }
    })
    .await
    .unwrap_or_else(|_| panic!("{expected} accepted commands are registered and tracked"));
}

async fn disconnect_after_registration(server: &TestServer, id: &str, expected: usize) {
    let address = server.address;
    let body = command(id);
    let disconnected = tokio::task::spawn_blocking(move || {
        let mut stream = TcpStream::connect_timeout(&address, TEST_TIMEOUT).unwrap();
        stream.set_write_timeout(Some(TEST_TIMEOUT)).unwrap();
        write!(
            stream,
            "POST /api/game/commands HTTP/1.1\r\nHost: {address}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            body.len()
        )
        .unwrap();
        stream.write_all(&body).unwrap();
        // Hold the socket while the test observes the shared production state.
        stream
    })
    .await
    .unwrap();
    wait_for_registration(&server.state, expected).await;
    // Retry registration and completion-tracker ownership are both established.
    drop(disconnected);
}

async fn wait_for_revision(handle: &RuntimeHandle, revision: u64) {
    timeout(TEST_TIMEOUT, async {
        loop {
            let view = handle.view();
            if view.revision >= revision {
                return;
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("writer view reaches the required applied revision");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn inflight_same_key_coalesces_and_pending_conflict_cannot_overwrite() {
    let (server, gate, clock) = fixture();
    let mut waiters = Vec::new();
    for _ in 0..12 {
        let address = server.address;
        waiters.push(tokio::spawn(post(address, command("inflight"))));
    }
    timeout(TEST_TIMEOUT, gate.wait_entered(1))
        .await
        .expect("one actual writer execution reaches the gate");

    let conflict_response = post(server.address, conflict("inflight")).await;
    assert_eq!(conflict_response.status, 409);
    let while_pending = get(server.address).await;
    assert_eq!(while_pending.json()["game"]["wire"], "2");
    assert_eq!(while_pending.json()["game"]["lifetime_clips"], "0");

    gate.release();
    let mut responses = Vec::new();
    for waiter in waiters {
        responses.push(timeout(TEST_TIMEOUT, waiter).await.unwrap().unwrap());
    }
    assert_eq!(responses[0].status, 200);
    assert!(responses.windows(2).all(|pair| pair[0] == pair[1]));
    let first = responses[0].clone();
    assert_eq!(first.json()["revision"], 1);
    let after = get(server.address).await;
    assert_eq!(after.json()["game"]["wire"], "1");
    assert_eq!(after.json()["game"]["lifetime_clips"], "1");

    clock.advance(Duration::from_millis(10));
    timeout(TEST_TIMEOUT, async {
        loop {
            if server.handle.view().game.clock.update_count() == 1 {
                break;
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .unwrap();
    assert_eq!(post(server.address, command("inflight")).await, first);
    assert_eq!(post(server.address, conflict("inflight")).await.status, 409);
    assert_eq!(
        post(server.address, command("other-legal")).await.status,
        200
    );
    let final_view = server.handle.view();
    assert_eq!(final_view.game.pro.wire.to_string(), "0");
    assert_eq!(final_view.game.pro.lifetime_clips.to_string(), "2");
    assert_eq!(final_view.revision, 3);
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn final_stock_contention_and_rule_rejection_both_replay_first_terminal_results() {
    let gate = Arc::new(CommandTestGate::default());
    let clock = Arc::new(TestClock::new());
    let mut state = state_with_wire("1");
    state.pro.funds = Amount::zero();
    let server = TestServer::start(state, Arc::clone(&gate), clock);
    let a = tokio::spawn(post(server.address, command("winner")));
    timeout(TEST_TIMEOUT, gate.wait_entered(1)).await.unwrap();
    let b = tokio::spawn(post(server.address, command("one-stock")));
    let a_retry = tokio::spawn(post(server.address, command("winner")));
    gate.release();

    let a = timeout(TEST_TIMEOUT, a).await.unwrap().unwrap();
    let b = timeout(TEST_TIMEOUT, b).await.unwrap().unwrap();
    let a_retry = timeout(TEST_TIMEOUT, a_retry).await.unwrap().unwrap();
    assert_eq!(a.status, 200);
    assert_eq!(a_retry, a);
    assert_eq!(b.status, 422);
    assert_eq!(b.json()["status"], "rule_rejected");
    assert_eq!(b.json()["reason"], "insufficient_wire");
    assert_eq!(b.json()["revision"], 1);
    assert_eq!(post(server.address, command("one-stock")).await, b);
    assert_eq!(
        post(server.address, conflict("one-stock")).await.status,
        409
    );

    let new_rejection = post(server.address, command("another-rejection")).await;
    assert_eq!(
        new_rejection.status, 422,
        "a different ID is independently serviced"
    );
    assert_eq!(
        post(server.address, command("another-rejection")).await,
        new_rejection
    );
    assert_eq!(
        post(server.address, command("winner")).await,
        a,
        "terminal success replays after the original command would be unaffordable"
    );
    let view = server.handle.view();
    assert_eq!(view.game.pro.wire.to_string(), "0");
    assert_eq!(view.game.pro.lifetime_clips.to_string(), "1");
    assert_eq!(view.game.pro.unsold_clips.to_string(), "1");
    assert_eq!(view.game.pro.unused_clips.to_string(), "1");
    assert_eq!(view.game.pro.funds.to_string(), "0");
    assert_eq!(view.revision, 1);
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn accepted_socket_disconnect_still_completes_once_and_retry_gets_terminal_result() {
    let (server, gate, _clock) = fixture();
    let address = server.address;
    let body = command("disconnect");
    let disconnected = tokio::task::spawn_blocking(move || {
        let mut stream = TcpStream::connect_timeout(&address, TEST_TIMEOUT).unwrap();
        stream.set_write_timeout(Some(TEST_TIMEOUT)).unwrap();
        write!(
            stream,
            "POST /api/game/commands HTTP/1.1\r\nHost: {address}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            body.len()
        )
        .unwrap();
        stream.write_all(&body).unwrap();
        // Keep the real client connection open until the actual writer gate
        // proves that the typed command was accepted by the runtime queue.
        stream
    })
    .await
    .unwrap();
    timeout(TEST_TIMEOUT, gate.wait_entered(1))
        .await
        .expect("accepted writer operation reaches the real execution gate");
    // Acceptance is now established independently of socket write completion.
    // Disconnect before starting the retry and before releasing the writer.
    drop(disconnected);

    let retry = tokio::spawn(post(server.address, command("disconnect")));
    assert!(
        timeout(Duration::from_millis(100), gate.wait_entered(2))
            .await
            .is_err(),
        "a retry coalesces rather than enqueueing a second writer operation"
    );
    gate.release();
    let first_observed = timeout(TEST_TIMEOUT, retry).await.unwrap().unwrap();
    assert_eq!(first_observed.status, 200);
    assert_eq!(first_observed.json()["revision"], 1);
    assert_eq!(
        post(server.address, command("disconnect")).await,
        first_observed
    );
    let view = server.handle.view();
    assert_eq!(view.game.pro.wire.to_string(), "1");
    assert_eq!(view.game.pro.lifetime_clips.to_string(), "1");
    assert_eq!(view.game.pro.unsold_clips.to_string(), "1");
    assert_eq!(view.game.pro.unused_clips.to_string(), "1");
    assert_eq!(view.revision, 1);
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn production_serve_drains_21_accepted_disconnected_commands_before_return() {
    let gate = Arc::new(CommandTestGate::default());
    let clock = Arc::new(TestClock::new());
    let mut server = TestServer::start(state_with_wire("1000"), Arc::clone(&gate), clock);
    for index in 0..21 {
        disconnect_after_registration(&server, &format!("accepted-{index}"), index + 1).await;
    }
    timeout(TEST_TIMEOUT, gate.wait_entered(1))
        .await
        .expect("one accepted command is local pending at the real writer");
    let active_stream = connect_active_stream(server.address, None);
    assert_eq!(server.state.retry.registered_count(), 21);
    assert_eq!(server.state.retry.tracked_count(), 21);
    let state = server.state.clone();
    let handle = server.handle.clone();

    // Exercise the exact serve_with_state path used by public serve, including
    // runtime admission close and the final accepted-publication join.
    server.initiate_shutdown();
    server.wait_shutdown_requested().await;
    gate.release();
    server.wait_stopped().await;
    let active_stream = active_stream;
    let mut terminal_sse = Vec::new();
    active_stream
        .take(64 * 1024)
        .read_to_end(&mut terminal_sse)
        .expect("active SSE reaches EOF during accepted-command drain");
    assert!(
        terminal_sse
            .windows(b"game_view".len())
            .any(|window| window == b"game_view")
    );

    let outcomes: Vec<_> = (0..21)
        .map(|index| {
            let id = format!("accepted-{index}");
            let (status, body) = state
                .retry
                .terminal_status_body(&id)
                .unwrap_or_else(|| panic!("{id} published before serve returned"));
            (index, status, body)
        })
        .collect();
    for (index, status, body) in outcomes {
        assert_eq!(status, 200, "accepted command {index} must not be lost");
        assert_eq!(
            String::from_utf8(body).unwrap(),
            format!("{{\"status\":\"applied\",\"revision\":{}}}", index + 1)
        );
    }
    assert_eq!(state.retry.registered_count(), 21);
    assert_eq!(
        state.retry.tracked_count(),
        0,
        "publication tasks are joined"
    );
    let first = state.retry.terminal_status_body("accepted-0").unwrap();
    assert_eq!(state.retry.terminal_status_body("accepted-0"), Some(first));
    let view = handle.view();
    assert_eq!(view.revision, 21);
    assert_eq!(view.game.pro.wire.to_string(), "979");
    assert_eq!(view.game.pro.lifetime_clips.to_string(), "21");
    assert_eq!(view.game.pro.unsold_clips.to_string(), "21");
    assert_eq!(view.game.pro.unused_clips.to_string(), "21");
    assert!(view.process.command_batches >= 2);
    assert_eq!(view.process.max_commands_in_turn, 16);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn queue_full_503_does_not_bind_key_and_tracked_drain_allows_later_success() {
    let gate = Arc::new(CommandTestGate::default());
    let clock = Arc::new(TestClock::new());
    let server = TestServer::start(state_with_wire("1000"), Arc::clone(&gate), clock);
    let running = tokio::spawn(post(server.address, command("running")));
    timeout(TEST_TIMEOUT, gate.wait_entered(1)).await.unwrap();
    wait_for_registration(&server.state, 1).await;

    let queued: Vec<_> = (0..crate::runtime::COMMAND_QUEUE_CAPACITY)
        .map(|index| tokio::spawn(post(server.address, command(&format!("queued-{index}")))))
        .collect();
    wait_for_registration(&server.state, 1 + crate::runtime::COMMAND_QUEUE_CAPACITY).await;
    let overflow = post(server.address, command("overflow-key")).await;
    assert_eq!(overflow.status, 503);
    assert_eq!(
        overflow.json(),
        json!({"status":"unavailable", "reason":"queue_full"})
    );
    assert!(
        server
            .state
            .retry
            .terminal_status_body("overflow-key")
            .is_none(),
        "pre-acceptance failure must not reserve a retry entry"
    );

    gate.release();
    assert_eq!(
        timeout(TEST_TIMEOUT, running)
            .await
            .unwrap()
            .unwrap()
            .status,
        200
    );
    for response in queued {
        assert_eq!(
            timeout(TEST_TIMEOUT, response)
                .await
                .unwrap()
                .unwrap()
                .status,
            200
        );
    }
    let rebound = post(server.address, command("overflow-key")).await;
    assert_eq!(rebound.status, 200);
    assert_eq!(post(server.address, command("overflow-key")).await, rebound);
    wait_for_revision(&server.handle, 66).await;
    let view = server.handle.view();
    assert_eq!(view.game.pro.wire.to_string(), "934");
    assert_eq!(view.game.pro.lifetime_clips.to_string(), "66");
    assert_eq!(view.game.pro.unused_clips.to_string(), "66");
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn health_routes_expose_typed_failures_without_mutating_or_stopping_the_world() {
    let gate = Arc::new(CommandTestGate::default());
    gate.release();
    let clock = Arc::new(TestClock::new());
    let health = PersistenceHealth::new(Duration::from_secs(30), 0, 0);
    let server = TestServer::start_with_health(
        state_with_wire("2"),
        Arc::clone(&gate),
        Arc::clone(&clock),
        health.clone(),
    );
    let live = get(server.address).await;
    assert_eq!(live.status, 200);
    let live = request(server.address, "GET", "/api/health/live", Vec::new()).await;
    assert_eq!(live.status, 200);
    assert_eq!(live.body, br#"{"status":"ok"}"#);

    let ready = request(server.address, "GET", "/api/health/ready", Vec::new()).await;
    assert_eq!(ready.status, 200);
    let ready_json = ready.json();
    let mut fields = ready_json
        .as_object()
        .unwrap()
        .keys()
        .map(String::as_str)
        .collect::<Vec<_>>();
    fields.sort_unstable();
    assert_eq!(
        fields,
        [
            "consecutive_failures",
            "current_attempt",
            "last_committed_revision",
            "last_committed_sequence",
            "last_failure_code",
            "latest_captured_revision",
            "latest_captured_sequence",
            "live",
            "pending_snapshot_count",
            "phase",
            "ready",
            "snapshot_overdue",
            "write_in_progress",
        ]
    );
    assert_eq!(ready_json["phase"], "ready");
    assert_eq!(ready_json["last_committed_revision"], 0);
    assert_eq!(ready_json["last_committed_sequence"], 0);
    assert_eq!(ready_json["latest_captured_revision"], 0);
    assert_eq!(ready_json["pending_snapshot_count"], 0);
    assert_eq!(ready_json["last_failure_code"], Value::Null);
    assert!(!ready.body.is_empty());
    let printed = String::from_utf8(ready.body).unwrap();
    for forbidden in [
        "SELECT",
        "INSERT",
        "sqlite3",
        "rng_state",
        "payload",
        "retry",
    ] {
        assert!(!printed.contains(forbidden));
    }

    // A coalesced pending snapshot is distinct from the one in-flight write.
    health.captured(1, 1, 0);
    assert_eq!(
        request(server.address, "GET", "/api/health/ready", Vec::new())
            .await
            .json()["pending_snapshot_count"],
        1
    );
    health.pending_taken();
    health.write_started(1, false);
    let saving = request(server.address, "GET", "/api/health/ready", Vec::new())
        .await
        .json();
    assert_eq!(saving["pending_snapshot_count"], 0);
    assert_eq!(saving["write_in_progress"], true);
    health.write_failed(PersistenceFailure::DatabaseBusy, true, 2);
    let failed = request(server.address, "GET", "/api/health/ready", Vec::new()).await;
    assert_eq!(failed.status, 503);
    let failed = failed.json();
    assert_eq!(failed["phase"], "retrying");
    assert_eq!(failed["ready"], false);
    assert_eq!(failed["live"], true);
    assert_eq!(failed["current_attempt"], 2);
    assert_eq!(failed["last_failure_code"], "database_busy");
    assert_eq!(failed["last_committed_revision"], 0);
    assert_eq!(failed["latest_captured_revision"], 1);

    let applied = post(server.address, command("health-does-not-stop-world")).await;
    assert_eq!(applied.status, 200);
    clock.advance(Duration::from_millis(10));
    timeout(TEST_TIMEOUT, async {
        loop {
            if server.handle.view().game.clock.update_count() == 1 {
                break;
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .unwrap();
    let live_view = server.handle.view();
    assert_eq!(live_view.game.pro.wire.to_string(), "1");
    assert_eq!(live_view.game.pro.lifetime_clips.to_string(), "1");
    assert!(live_view.process.lag_debt_nanos == 0);

    health.committed(1, 1, 1);
    let healthy = request(server.address, "GET", "/api/health/ready", Vec::new()).await;
    assert_eq!(healthy.status, 200);
    let healthy = healthy.json();
    assert_eq!(healthy["current_attempt"], 0);
    assert_eq!(healthy["consecutive_failures"], 0);
    assert_eq!(healthy["last_failure_code"], Value::Null);
    health.observe(6_001);
    assert!(!health.snapshot().snapshot_overdue);
    health.observe(6_002);
    let overdue = request(server.address, "GET", "/api/health/ready", Vec::new()).await;
    assert_eq!(overdue.status, 503);
    assert_eq!(overdue.json()["snapshot_overdue"], true);
    health.committed(2, 2, 6_002);
    assert_eq!(
        request(server.address, "GET", "/api/health/ready", Vec::new())
            .await
            .status,
        200
    );

    let before = server.handle.view();
    for path in ["/api/health/live", "/api/health/ready"] {
        let response = request(
            server.address,
            "POST",
            path,
            br#"{"actor":"other-world","game_id":"forbidden"}"#.to_vec(),
        )
        .await;
        assert_eq!(response.status, 405);
    }
    let after = server.handle.view();
    assert_eq!(after.revision, before.revision);
    assert_eq!(after.game.pro, before.game.pro);
    assert_eq!(after.game.clock, before.game.clock);
    assert_eq!(after.game.rng_state_hex(), before.game.rng_state_hex());
    assert!(live_view.process.lag_debt_nanos == 0);
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn real_view_preserves_huge_tiny_and_zero_amounts_without_exposing_internal_state() {
    let gate = Arc::new(CommandTestGate::default());
    gate.release();
    let clock = Arc::new(TestClock::new());
    let mut state = GameState::fresh(GameRng::from_test_seed([11_u8; 32]));
    state.pro.funds = Amount::parse("0.000000000000000001").unwrap();
    state.pro.price_per_clip = Amount::parse("9007199254740993").unwrap();
    state.pro.wire_quote =
        Amount::parse("30000000000000000000000000000000000000000000000000000001").unwrap();
    let server = TestServer::start(state, gate, clock);
    let rng_before = server.handle.view().game.rng_state_hex();
    let run_before = server.handle.view().run_id.clone();

    let first = get(server.address).await;
    assert_eq!(first.status, 200);
    let raw = first.json();
    assert_eq!(raw["game"]["funds"], "0.000000000000000001");
    assert_eq!(raw["game"]["price_per_clip"], "9007199254740993");
    assert_eq!(
        raw["game"]["wire_quote"],
        "30000000000000000000000000000000000000000000000000000001"
    );
    assert_eq!(raw["game"]["lifetime_clips"], "0");
    assert_eq!(raw["game"]["unsold_clips"], "0");
    assert_eq!(raw["game"]["unused_clips"], "0");
    assert!(raw.get("rng").is_none());
    assert!(raw.get("retry").is_none());
    assert!(raw.get("process").is_none());
    assert!(raw.get("database_path").is_none());
    assert!(raw["schema_version"].is_u64());
    assert!(raw["revision"].is_u64());
    assert!(raw["clock"]["update_count"].is_u64());
    for amount in ["funds", "price_per_clip", "wire_quote", "lifetime_clips"] {
        assert!(raw["game"][amount].is_string());
    }

    let second = get(server.address).await;
    assert_eq!(second, first, "fake-clock pure views are byte-stable");
    let after = server.handle.view();
    assert_eq!(after.game.rng_state_hex(), rng_before);
    assert_eq!(after.run_id, run_before);
    assert_eq!(after.revision, 0);
    assert_eq!(after.game.pro.lifetime_clips.to_string(), "0");
    server.stop().await;
}

struct TypedViewStream {
    reader: BufReader<TcpStream>,
    max_frame_bytes: usize,
}

impl TypedViewStream {
    fn connect(address: SocketAddr, last_event_id: Option<&str>) -> Self {
        Self::connect_with_limit(address, last_event_id, 96 * 1024)
    }

    fn connect_with_limit(
        address: SocketAddr,
        last_event_id: Option<&str>,
        max_frame_bytes: usize,
    ) -> Self {
        Self {
            reader: BufReader::new(connect_active_stream(address, last_event_id)),
            max_frame_bytes,
        }
    }

    fn next(&mut self) -> (String, GameView) {
        // Five concurrently wide C01 fields make these particular full frames
        // larger than the separate 64 KiB limit used by ordinary SSE probes.
        let mut pending = Vec::new();
        while !pending.ends_with(b"\n\n") {
            let mut header = String::new();
            (&mut self.reader).take(32).read_line(&mut header).unwrap();
            assert!(header.ends_with("\r\n"));
            let size = usize::from_str_radix(header.trim(), 16).unwrap();
            assert!(size > 0 && size + pending.len() <= self.max_frame_bytes);
            let offset = pending.len();
            pending.resize(offset + size, 0);
            self.reader.read_exact(&mut pending[offset..]).unwrap();
            let mut ending = [0; 2];
            self.reader.read_exact(&mut ending).unwrap();
            assert_eq!(ending, *b"\r\n");
        }
        let text = std::str::from_utf8(&pending).unwrap();
        let mut lines = text.lines();
        let mut header = [lines.next().unwrap(), lines.next().unwrap()];
        header.sort_unstable();
        assert_eq!(header[0], "event: game_view");
        let id = header[1].strip_prefix("id: ").unwrap();
        let data = lines.next().unwrap().strip_prefix("data: ").unwrap();
        assert_eq!(lines.next(), Some(""));
        let view: GameView = serde_json::from_str(data).expect("typed SSE GameView");
        assert_eq!(id, format!("{}:{}", view.run_id, view.revision.get()));
        (id.to_owned(), view)
    }
}

fn integral(text: &str) -> IntegralAmount {
    Amount::parse(text).unwrap().integral().unwrap()
}

fn nonnegative(text: &str) -> NonNegativeAmount {
    Amount::parse(text).unwrap().nonnegative().unwrap()
}

fn retained_server(state: &GameState) -> (TestServer, Arc<TestClock>) {
    let bytes = Snapshot::capture(state, 0)
        .unwrap()
        .to_canonical_bytes()
        .unwrap();
    let retained = Snapshot::from_canonical_bytes(&bytes)
        .unwrap()
        .restore()
        .unwrap();
    assert_eq!(retained.state.pro, state.pro);
    let gate = Arc::new(CommandTestGate::default());
    gate.release();
    let clock = Arc::new(TestClock::new());
    (
        TestServer::start(retained.state, gate, Arc::clone(&clock)),
        clock,
    )
}

fn retained_computing(lifetime: &str, wire: &str) -> GameState {
    let mut state = state_with_wire(wire);
    state.pro.lifetime_clips = nonnegative(lifetime);
    state.pro.unused_clips = state.pro.lifetime_clips.clone();
    state.pro.clips_sold = state.pro.lifetime_clips.clone();
    state.pro.computing_hidden = false;
    state.pro.projects_hidden = false;
    state.pro.trust_target_predecessor = IntegralAmount::from_i128(2_000);
    state.pro.next_trust_target = IntegralAmount::from_i128(3_000);
    state
}

async fn tick_to(server: &TestServer, clock: &TestClock, ticks: u64) {
    assert!(ticks > 0 && ticks < 6_000);
    let mut watch = server.handle.subscribe();
    let target = watch.borrow().game.clock.update_count() + ticks;
    clock.advance(Duration::from_millis(10 * ticks));
    let live = timeout(
        TEST_TIMEOUT,
        watch.wait_for(|view| view.game.clock.update_count() >= target),
    )
    .await
    .unwrap()
    .unwrap();
    assert_eq!(live.game.clock.update_count(), target);
}

async fn typed_get(address: SocketAddr) -> GameView {
    let response = get(address).await;
    assert_eq!(response.status, 200);
    serde_json::from_slice(&response.body).expect("typed GET GameView")
}

async fn assert_live_reconnect(address: SocketAddr, id: &str, expected: &GameView) {
    assert_eq!(&typed_get(address).await, expected);
    let (baseline_id, baseline) = TypedViewStream::connect(address, Some(id)).next();
    assert_eq!(
        baseline_id,
        format!("{}:{}", expected.run_id, expected.revision.get())
    );
    assert_eq!(&baseline, expected);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn retained_first_tick_ops_width_overflow_decodes_live() {
    let zeros = "0".repeat(MAX_CANONICAL_BYTES - 1);
    let nines = "9".repeat(MAX_CANONICAL_BYTES);
    let large = format!("1{zeros}");
    for (start, next) in [
        (&large, format!("{large}.1")),
        (&nines, format!("{nines}.1")),
    ] {
        let mut state = retained_computing("2000", "0");
        state.pro.memory = integral(&large);
        state.pro.standard_ops = nonnegative(start);
        let (server, clock) = retained_server(&state);
        let mut stream = TypedViewStream::connect(server.address, None);
        let (id, initial) = stream.next();
        assert_eq!(initial, typed_get(server.address).await);
        assert_eq!(initial.game.standard_ops.to_string(), start.as_str());
        tick_to(&server, &clock, 1).await;
        let (_, updated) = stream.next();
        assert_eq!(updated.revision.get(), 1);
        assert_eq!(updated.game.standard_ops.to_string(), next);
        assert_eq!(updated.game.combined_ops, updated.game.standard_ops);
        assert_eq!(next.len(), MAX_CANONICAL_BYTES + 2);
        drop(stream);
        assert_live_reconnect(server.address, &id, &updated).await;
        server.stop().await;
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn retained_max_standard_and_combined_ops_decode_live() {
    let mut state = retained_computing("2000", "0");
    let nines = "9".repeat(MAX_CANONICAL_BYTES);
    let max = integral(&nines);
    state.pro.processors = max.clone();
    state.pro.memory = max;
    state.pro.standard_ops = nonnegative("0.000000000000000001");
    state.pro.temporary_ops = nonnegative("1000.000000000000000001");
    let (server, clock) = retained_server(&state);
    let mut stream = TypedViewStream::connect(server.address, None);
    let (initial_id, initial) = stream.next();
    assert_eq!(initial, typed_get(server.address).await);
    assert_eq!(
        initial.game.standard_ops.to_string(),
        "0.000000000000000001"
    );
    drop(stream);

    // Two clock jumps below the existing 60 s discontinuity threshold;
    // all 9,998 intervening ticks use the real single-writer path.
    tick_to(&server, &clock, 5_000).await;
    tick_to(&server, &clock, 4_998).await;
    let mut stream = TypedViewStream::connect(server.address, Some(&initial_id));
    let (prior_id, baseline) = stream.next();
    assert_eq!(baseline.revision.get(), 9_998);
    assert_eq!(baseline, typed_get(server.address).await);
    tick_to(&server, &clock, 1).await;
    let (standard_id, standard) = stream.next();
    let capacity = format!("{nines}000");
    // S_9999 = (B−1) * 9999/10 + 10^-18. Use the exact arithmetic rather
    // than a decimal approximation to preserve the final fractional digit.
    let whole = max_ops_at_9999();
    assert_eq!(standard.revision.get(), 9_999);
    assert_eq!(standard.game.standard_ops.to_string(), whole);
    assert_eq!(whole.len(), 16_406);
    assert_live_reconnect(server.address, &prior_id, &standard).await;
    tick_to(&server, &clock, 1).await;
    let (_, combined) = stream.next();
    assert_eq!(combined.revision.get(), 10_000);
    assert_eq!(combined.game.standard_ops.to_string(), capacity);
    assert_eq!(combined.game.standard_ops_capacity.to_string(), capacity);
    let sum = format!(
        "1{}.000000000000000001",
        "0".repeat(MAX_CANONICAL_BYTES + 3)
    );
    assert_eq!(sum.len(), 16_407);
    assert_eq!(combined.game.combined_ops.to_string(), sum);
    drop(stream);
    assert_live_reconnect(server.address, &standard_id, &combined).await;
    server.stop().await;
}

fn max_ops_at_9999() -> String {
    let ten = num_bigint::BigInt::from(10u8);
    let b = ten.pow(u32::try_from(MAX_CANONICAL_BYTES).unwrap());
    let whole = (b - 1u8) * 9_999u16 / ten;
    format!("{whole}.100000000000000001")
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn retained_max_trust_award_and_memory_allocation_decode_live() {
    let nines = "9".repeat(MAX_CANONICAL_BYTES);
    let b = format!("1{}", "0".repeat(MAX_CANONICAL_BYTES));
    let mut state = retained_computing("2999", "1");
    state.pro.trust = integral(&nines);
    let (server, _) = retained_server(&state);
    let mut stream = TypedViewStream::connect(server.address, None);
    let (id, initial) = stream.next();
    assert_eq!(initial, typed_get(server.address).await);
    assert_eq!(initial.game.trust.to_string(), nines);
    assert_eq!(
        post(server.address, command("max-trust-make")).await.status,
        200
    );
    let (_, awarded) = stream.next();
    assert_eq!(awarded.game.lifetime_clips.to_string(), "3000");
    assert_eq!(awarded.game.trust.to_string(), b);
    assert_eq!(awarded.game.next_trust_target.to_string(), "5000");
    assert_eq!(
        awarded.game.available_trust.to_string(),
        format!("{}8", "9".repeat(MAX_CANONICAL_BYTES - 1))
    );
    drop(stream);
    assert_live_reconnect(server.address, &id, &awarded).await;
    server.stop().await;

    let mut state = retained_computing("2999", "2001");
    state.pro.memory = integral(&nines);
    state.pro.trust = state.pro.memory.clone();
    state.pro.auto_clippers = IntegralAmount::from_i128(200_100);
    state.pro.auto_clipper_revealed = true;
    let (server, clock) = retained_server(&state);
    let mut stream = TypedViewStream::connect(server.address, None);
    let (id, initial) = stream.next();
    assert_eq!(initial, typed_get(server.address).await);
    assert_eq!(initial.game.memory.to_string(), nines);
    assert_eq!(initial.game.available_trust.to_string(), "0");
    tick_to(&server, &clock, 1).await;
    let (award_id, awarded) = stream.next();
    assert_eq!(awarded.game.lifetime_clips.to_string(), "5000");
    assert_eq!(
        awarded.game.trust.to_string(),
        format!("1{}1", "0".repeat(MAX_CANONICAL_BYTES - 1))
    );
    assert_eq!(awarded.game.available_trust.to_string(), "1");
    assert_eq!(awarded.game.next_trust_target.to_string(), "8000");
    assert_live_reconnect(server.address, &id, &awarded).await;
    let response = post(
        server.address,
        br#"{"command_id":"max-memory","type":"add_memory","arguments":{}}"#.to_vec(),
    )
    .await;
    assert_eq!(response.status, 200);
    let (_, allocated) = stream.next();
    assert_eq!(allocated.revision.get(), 2);
    assert_eq!(allocated.game.processors.to_string(), "1");
    assert_eq!(allocated.game.available_trust.to_string(), "0");
    assert_eq!(allocated.game.memory.to_string(), b);
    assert_eq!(
        allocated.game.standard_ops_capacity.to_string(),
        format!("{b}000")
    );
    assert_eq!(allocated.game.standard_ops.to_string(), "0.1");
    drop(stream);
    assert_live_reconnect(server.address, &award_id, &allocated).await;
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn retained_large_trust_cursor_and_available_trust_decode_live() {
    // This frame carries three wide C01 values, a wide award, and up to
    // three ordinary-bound M1 ledgers. Give only this fixture their budget.
    let limit = 7 * (MAX_CANONICAL_BYTES + 1) + 2 * 1024;
    let zeros = "0".repeat(MAX_CANONICAL_BYTES - 1);
    let prior = format!("7{}", "9".repeat(MAX_CANONICAL_BYTES - 1));
    let mut state = retained_computing(&prior, "1");
    state.pro.trust = integral(&"9".repeat(MAX_CANONICAL_BYTES));
    state.pro.memory = IntegralAmount::from_i128(0);
    state.pro.processors = IntegralAmount::from_i128(0);
    state.pro.trust_target_predecessor = integral(&format!("7{zeros}"));
    state.pro.next_trust_target = integral(&format!("8{zeros}"));
    let (server, _) = retained_server(&state);
    let mut stream = TypedViewStream::connect_with_limit(server.address, None, limit);
    let (id, initial) = stream.next();
    assert_eq!(initial, typed_get(server.address).await);
    assert_eq!(
        post(server.address, command("max-cursor-make"))
            .await
            .status,
        200
    );
    let (_, awarded) = stream.next();
    assert_eq!(awarded.game.lifetime_clips.to_string(), format!("8{zeros}"));
    assert_eq!(
        awarded.game.next_trust_target.to_string(),
        format!("15{zeros}")
    );
    assert_eq!(awarded.game.trust.to_string(), format!("10{zeros}"));
    assert_eq!(
        awarded.game.available_trust.amount(),
        awarded.game.trust.amount()
    );
    drop(stream);
    assert_eq!(typed_get(server.address).await, awarded);
    let (_, reconnected) =
        TypedViewStream::connect_with_limit(server.address, Some(&id), limit).next();
    assert_eq!(reconnected, awarded);
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn live_c01_amount_guards_remain_field_local_and_canonical() {
    let (server, _) = retained_server(&retained_computing("2000", "0"));
    let baseline = get(server.address).await.json();
    for (field, limit) in [
        ("trust", 16_385),
        ("available_trust", 16_385),
        ("next_trust_target", 16_399),
        ("memory", 16_385),
        ("standard_ops_capacity", 16_388),
        ("standard_ops", 16_406),
        ("combined_ops", 16_407),
        ("processors", 16_384),
        ("temporary_ops", 16_384),
    ] {
        let mut view = baseline.clone();
        view["game"][field] = json!("9".repeat(limit));
        assert!(
            serde_json::from_value::<GameView>(view.clone()).is_ok(),
            "{field}"
        );
        for invalid in ["9".repeat(limit + 1), "01".to_owned(), "1.0".to_owned()] {
            view["game"][field] = json!(invalid);
            assert!(
                serde_json::from_value::<GameView>(view.clone()).is_err(),
                "{field}"
            );
        }
    }
    server.stop().await;
}
