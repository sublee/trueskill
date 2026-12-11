# TrueSkill 구현 점검: numpy 가속, 논문 대비 결함, 팩터그래프 보존 문제

이 문서는 세 가지 질문에 답합니다.

1. 연산을 numpy로 옮기면 얼마나 빨라지는가
2. 원 논문과 비교했을 때 이 구현에 결함이 있는가
3. "원 논문은 팩터그래프를 보존하는데 이 구현은 한 번 평가하고 버린다. 그래서 논문만큼 빨리 수렴하지 못한다"는 지적이 맞는가, 맞다면 그래프를 DB에 어떻게 저장할 것인가

근거 자료는 원문 두 편입니다. 논문 PDF에서 직접 인용했습니다.

- [TS06] Herbrich, Minka, Graepel. *TrueSkill™: A Bayesian Skill Rating System*. NIPS 2006.
- [TTT07] Dangauthier, Herbrich, Minka, Graepel. *TrueSkill Through Time: Revisiting the History of Chess*. NIPS 2007.

수치는 모두 이 저장소의 스크립트로 재현할 수 있습니다(`experiments/`, `batchtest.py`).

---

## 1. 결론 요약

| 질문 | 답 |
|---|---|
| 팩터그래프를 버리는 것이 원 논문과 다른가? | **아니오.** [TS06]은 경기마다 그래프를 만들고, 사후분포를 다음 경기의 사전분포로 쓰는 *온라인 필터*(Gaussian density filtering)입니다. 이 구현은 그 방식을 그대로 따릅니다. 그래프를 보존하는 것은 후속 논문 [TTT07]의 방법입니다. |
| 그래프를 보존하면 더 빨리 수렴하는가? | **조금 그렇습니다.** 같은 경기 수에서 추정 오차(RMSE)가 4–5% 줄고, 같은 정확도에 필요한 경기 수는 약 10% 줄었습니다(합성 실험). 대신 계산량이 8–13배 늘고, 저장량은 경기 이력에 비례해 커집니다. [TS06]이 말하는 "빠른 수렴"은 σ가 학습률을 자동으로 정하는 효과입니다. 이 구현에도 이미 들어 있습니다. |
| 다른 결함이 있는가? | 수치 안정성 결함이 있습니다. 큰 이변 경기에서 `FloatingPointError`가 나고(scipy 백엔드 포함), 기본 백엔드는 정밀도가 약 1e-7에 그칩니다. `pdf`의 σ 처리 버그도 있습니다(잠재 결함). 스케줄, 동역학 τ, 무승부 마진 공식은 논문과 일치합니다. |
| numpy 가속 | 한 경기를 numpy로 계산하면 오히려 느립니다. 여러 경기를 배열로 묶으면 `rate` 70–160배, `quality` 230–480배, 시간순 이력 재생 16배 빨라집니다. |
| DB 저장 | (선수, 경기) 출현마다 한 행을 두고, 거기에 가우시안 메시지 3개를 자연 파라미터 `(pi, tau)`로 저장합니다. EP에 꼭 필요한 상태는 행마다 `lik` 메시지 2개 숫자뿐입니다. 경기 내부 메시지는 저장하지 않고 다시 계산합니다. |

---

## 2. "팩터그래프를 버린다"는 지적 검증

### 2.1 원 논문 [TS06]이 실제로 하는 일

[TS06] §2(본문 p.3)은 이렇게 씁니다.

> "We need to be able to report skill estimates after each game and will therefore use an online learning scheme referred to as **Gaussian density filtering** [8]. **The posterior distribution is approximated to be Gaussian and is used as the prior distribution for the next game.**"

Figure 1 캡션에서 반복(iteration)하는 범위는 *한 경기 안*입니다.

> "First, all light arrow messages are updated from top to bottom. In the following, the schedule over the team performance (difference) nodes are iterated in the order of the numbers. Finally, the posterior over the skills is computed by updating all the dark arrow messages from bottom to top."

수렴 속도에 대한 주장(§4.1 Convergence Properties)도 그래프 보존과는 관계가 없습니다.

> "TrueSkill **automatically chooses the correct learning rate** whereas Elo only slowly converges to the target skill. … the observed convergence for these two players is ≈ 10 games!"

빠른 수렴의 원인은 선수마다 갖는 불확실도 σ입니다. σ가 크면 갱신 폭도 커집니다. 이 구현은 `Rating(mu, sigma)`로 σ를 추적하므로 이 성질을 그대로 갖습니다.

### 2.2 그래프 보존은 [TTT07]의 확장

[TTT07] §3.2는 원 TrueSkill("Vanilla TrueSkill")의 한계를 직접 지적합니다.

> "2. Information across years is only propagated forward in time. More concretely, if player A beats player B and player B later turns out to be very strong …, then Vanilla TrueSkill cannot propagate that information backwards in time to correct player A's skill estimate upwards."
>
> "The first forward pass of TTT is identical to the inference pass of Vanilla TrueSkill except that the forward messages … are stored. … This procedure is repeated forward and backward along the time series of skills until convergence."

정리하면, 지적의 사실 관계는 이렇습니다.

- "이 구현은 경기 그래프를 한 번 평가하고 버린다"는 **사실입니다**(`TrueSkill.rate`는 매번 그래프를 만들고 `Rating`만 돌려줍니다).
- "원 논문은 그래프를 보존한다"는 **사실이 아닙니다**. 원 논문 [TS06]도 버립니다.
- "그래서 잘못 구현됐다"도 **사실이 아닙니다**. 구현은 [TS06]을 따랐습니다.
- 다만 그래프를 보존하는 [TTT07]이 같은 데이터에서 더 정확한 것은 사실입니다. 이는 *기능 추가* 문제이지 버그가 아닙니다.

코드로도 확인했습니다. `History.forward()`(보존형 그래프의 첫 전방 패스)는 `TrueSkill.rate`를 경기마다 순서대로 호출한 결과와 4.6e-14 이내로 같습니다(`batchtest.py::test_history_forward_is_the_filter`). [TTT07]의 "첫 전방 패스는 Vanilla TrueSkill과 같다"는 문장과 맞습니다.

### 2.3 보존하면 얼마나 좋아지는가 (실험)

`experiments/filter_vs_smoothing.py`의 설정은 다음과 같습니다.

- 진짜 실력을 아는 합성 선수 500명, 무작위 1:1 매칭, 시드 3개 평균
- 같은 경기 집합으로 필터(현재 구현과 동일)와 스무딩([TTT07] 방식)을 비교
- 예측 지표(log loss, 정확도)는 두 방법 모두 보지 못한 다음 5000경기로 측정

| 선수당 경기 수 | 필터 RMSE | 스무딩 RMSE | 필터 순위상관 | 스무딩 순위상관 | 필터 logloss | 스무딩 logloss | 스윕 수 | 시간(필터/스무딩) |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 7.29 | 7.27 | 0.448 | 0.454 | 0.6314 | 0.6296 | 4.0 | 0.01s / 0.03s |
| 2 | 6.58 | 6.50 | 0.608 | 0.618 | 0.5827 | 0.5769 | 5.0 | 0.01s / 0.05s |
| 5 | 5.06 | 4.88 | 0.797 | 0.814 | 0.4871 | 0.4751 | 5.3 | 0.01s / 0.13s |
| 10 | 3.84 | 3.65 | 0.896 | 0.907 | 0.4211 | 0.4107 | 6.7 | 0.04s / 0.34s |
| 20 | 2.81 | 2.67 | 0.949 | 0.954 | 0.3821 | 0.3763 | 8.0 | 0.09s / 1.02s |
| 40 | 1.94 | 1.85 | 0.978 | 0.979 | 0.3548 | 0.3525 | 8.7 | 0.25s / 3.27s |

해석:

- 스무딩은 모든 지점에서 더 낫지만 개선 폭은 작습니다. RMSE가 4–5% 줄어듭니다. 필터가 같은 RMSE에 도달하려면 경기가 약 10% 더 필요합니다(로그 보간: 5→5.5, 10→11.2, 20→21.9경기).
- 비용은 큽니다. 스윕 한 번이 전체 이력을 두 번 훑고, 수렴까지 5–9 스윕이 걸립니다.
- 따라서 "보존해야 논문만큼 수렴한다"는 과장입니다. 보존은 정확도를 *조금* 더 얻는 선택지입니다.

스무딩의 진짜 이점은 *과거 추정치를 고친다*는 점입니다(선수 A가 이긴 상대 B가 나중에 강자로 밝혀지면 A의 과거 점수가 오름). 이력 분석, 부정 탐지, 리그 재정산처럼 과거 시점의 실력이 필요하다면 가치가 큽니다. 다음 매치메이킹만이 목적이라면 이득이 작습니다.

---

## 3. 원 논문 대비 결함 목록

모두 코드와 수치로 확인했습니다.

| # | 심각도 | 내용 | 근거 | 조치 |
|---|---|---|---|---|
| D1 | 높음 | **큰 이변 경기에서 `FloatingPointError`.** `v_win = pdf(x)/cdf(x)`, `w = v(v+x)`를 그대로 계산해 꼬리에서 0/0 또는 `w ∉ (0,1)`이 됩니다. scipy 백엔드도 실패합니다. 논문의 V, W는 모든 t에서 잘 정의됩니다. | `(−323.263, 2.965)`가 `(−48.441, 2.190)`을 이긴 경우와 `(0,1)`이 `(300,1)`을 이긴 경우 모두 기본·scipy 백엔드가 FPE를 냅니다. 50자리 mpmath 결과는 각각 μ=−273.0599, 8.2467입니다. | `trueskill.batch`가 `erfcx` 기반 안정형 공식과 연분수 꼬리로 계산합니다. 50자리 mpmath와 1e-8 이내로 일치하고, V/W의 상대오차는 1e-14입니다. |
| D2 | 중간 | **기본 백엔드 정밀도가 약 1e-7.** `erfc`가 Numerical Recipes 근사(분수 오차 1.2e-7)이고, `ppf`는 그 위에서 Newton 2회만 돕니다. | 무작위 1:1 300경기에서 μ 오차 최대 1.6e-6, `ppf` 오차 1.0e-7입니다. | batch는 정확한 `erfcx`를 씁니다. 기존 API를 바꾸려면 백엔드 교체가 필요합니다(아래 §6). |
| D3 | 낮음 | **작은 무승부 마진에서 `v_draw` 상쇄 오차.** `cdf(a) − cdf(b)`를 직접 뺍니다. | `dynamic_draw_probability`로 1:3 무승부를 계산하면 scipy 백엔드 오차가 2.4e-7입니다(40자리 mpmath 기준). batch는 4.5e-10입니다. | batch에서 `expm1`과 `erfcx`로 인수를 빼내 계산합니다. |
| D4 | 낮음(잠재) | **`backends.pdf`가 σ로 나누지 않고 곱합니다.** `pdf(1, 0, 2)`가 0.704를 냈습니다(정답 0.176). 현재는 σ=1로만 호출되어 결과에 영향이 없습니다. | `trueskill/backends.py` | **수정했습니다.** |
| D5 | 설계 | **부분 참여 가중치 0을 `min_delta`(수렴 판정 임계값)로 바꿉니다.** 서로 무관한 두 값을 묶어 버렸습니다. `quality()`는 가중치를 바꾸지 않아 `rate`와 기준이 다릅니다. 부분 참여는 [TS06]에 없는 확장입니다. | `TrueSkill.rate`의 `max(min_delta, w_)` | batch는 호환을 위해 같은 동작을 재현합니다. 바꿀지는 정책 결정입니다. |
| D6 | 성능 | `quality()`가 순수 파이썬 여인수 전개로 O(n⁵)입니다. 8팀이면 1.4ms 걸립니다. | 벤치마크 | batch `quality_arrays`는 `numpy.linalg`로 230–480배 빠릅니다. |

검토했지만 결함이 **아닌** 것:

- **내부 루프 10회 상한**: 2000경기 × {3, 4, 8, 16, 32, 64}팀으로 측정했습니다. 모두 5–6회 안에 `min_delta` 아래로 수렴했고, 상한 때문에 미수렴으로 끝난 경기는 0%였습니다.
- **동역학 τ**: 경기마다 사전분산에 τ²를 더합니다. [TS06]의 "additive variance component of τ² in the subsequent prior"와 같습니다.
- **무승부 마진**: `ε = Φ⁻¹((p+1)/2)·√(n₁+n₂)·β`는 [TS06] §4.1 식과 같습니다.
- **메시지 스케줄**: 2팀은 diff↔truncate를 반복하고, 다팀은 좌→우 후 우→좌로 돕니다. Figure 1의 순서와 같습니다.
- **한 경기 안의 메시지**: 스케줄이 도는 동안 모든 메시지가 유지됩니다. 버려지는 것은 경기가 *끝난 뒤*입니다.

기존 테스트 중 `test_deprecated_individual_rating_groups` 1건은 이번 변경 전부터 실패합니다(최신 pytest의 `deprecated_call` 동작 차이).

---

## 4. numpy 가속 (`trueskill/batch.py`)

### 4.1 설계

- 팩터그래프를 파이썬 객체 대신 배열 메시지로 표현합니다. 모양은 `(경기 G, 팀 T, 선수 P)`이고, 모자란 슬롯은 `mask`로 패딩합니다.
- [TS06] Figure 1 스케줄(밝은 화살표 → 팀 차이 체인 반복 → 어두운 화살표)을 그대로 따르되, G개 경기를 한 번에 계산합니다. 팀 수 T에 대한 루프만 파이썬에 남습니다.
- 경기마다 수렴 판정을 따로 하고, 수렴한 경기는 동결합니다. 그래서 `TrueSkill.rate`와 같은 결과가 나옵니다.
- 팀 내 "자기 제외 합"은 prefix/suffix 누적합으로 계산합니다(`total − x_i` 상쇄를 피하기 위해).

### 4.2 API

```python
from trueskill import batch

# 1) 배열 API (가장 빠름): (G, T, P)
mu, sigma = batch.rate_arrays(mu, sigma, ranks, weights=None, mask=None, env=env)
q = batch.quality_arrays(mu, sigma, env=env)

# 2) 리스트 API: [env.rate(m, r) for ...]와 같은 결과 (경기끼리 독립)
results = batch.rate_many(list_of_rating_groups, list_of_ranks, env=env)

# 3) 시간순 이력 재생: 경기마다 env.rate를 순서대로 부른 것과 같은 결과
ratings = batch.rate_sequence(games, ranks, env=env)  # games: [[[id,...], [id,...]], ...]
```

`rate_sequence`는 선수가 겹치지 않는 경기들을 "웨이브"로 묶어 한 번에 계산합니다. 선수별 경기 순서는 유지되므로 결과는 순차 처리와 같습니다(차이 4e-14).

### 4.3 정확도

| 비교 대상 | 최대 차이 |
|---|---|
| `TrueSkill.rate` (scipy 백엔드), 무작위 300경기, 다팀·가중치·무승부 포함 | 1.2e-11 |
| `TrueSkill.rate` (mpmath 40자리) | < 1e-9 |
| `TrueSkill.quality` | 3.9e-16 |
| 기본 백엔드 | 3.9e-5 (차이는 기본 백엔드의 1e-7 근사에서 옴, D2) |

### 4.4 속도 (`experiments/bench_batch.py`, 4코어 컨테이너)

| 형태 | 경기 수 | 순수 파이썬 µs/경기 | `rate_arrays` µs/경기 | `rate_many` µs/경기 | 배속 |
|---|---:|---:|---:|---:|---:|
| 1:1 | 1 | 236 | 267 | 347 | 1× |
| 1:1 | 10,000 | 92 | 0.57 | 7.1 | 162× |
| 4:4 | 10,000 | 213 | 1.42 | 16.4 | 150× |
| 8인 FFA | 10,000 | 1070 | 15.6 | 32.7 | 69× |
| 4팀×4인 | 10,000 | 586 | 5.7 | 31.6 | 103× |

- `quality`: 4:4는 233배, 8인 FFA는 479배 빨라졌습니다.
- 1:1 10만 경기, 선수 2만 명의 이력 재생: 순수 파이썬 8.5초, `rate_sequence` 0.54초(16배, 48웨이브).
- **한 경기만 계산하면 numpy가 더 느립니다**(호출당 고정비용). 따라서 기존 `TrueSkill.rate`를 numpy로 바꾸는 대신 배치 API를 따로 두었습니다. `rate_many`가 `rate_arrays`보다 느린 이유는 `Rating` 객체를 배열로 옮기는 파이썬 비용입니다. 대량 처리는 DB 컬럼을 배열로 바로 읽어 `rate_arrays`에 넣는 편이 좋습니다.
- GPU가 필요하면 같은 코드를 CuPy나 JAX로 옮기기 쉽습니다(분기는 `np.where`와 마스킹뿐). 다만 경기당 연산이 작아 수십만 경기 단위가 아니면 이득이 적습니다.

---

## 5. 팩터그래프 보존과 DB 저장 설계 (`trueskill/history.py`)

### 5.1 핵심 관찰: 그래프는 저장할 필요가 거의 없다

TTT 그래프는 두 부분으로 나뉩니다.

1. **선수별 시간 체인**: `s₁ — 동역학 — s₂ — 동역학 — …` 형태입니다. 각 변수에 연결된 메시지는 이전 쪽(`fwd`), 다음 쪽(`bwd`), 해당 경기(`lik`) 세 개뿐입니다.
2. **경기 서브그래프**: 퍼포먼스, 팀 합, 팀 차이, 절단 노드로 이루어집니다. 이 부분은 *cavity*(`fwd·bwd`)만 주어지면 처음부터 다시 계산할 수 있습니다. [TTT07]도 같은 방식입니다: "saving the upward messages … thus effectively dividing out the earlier upward message to avoid double counting".

따라서 **EP의 필수 상태는 출현(선수×경기)마다 `lik` 메시지 하나(숫자 2개)**입니다. `fwd`와 `bwd`는 `lik`에서 체인을 한 번 훑으면 재구성되지만, 증분 갱신을 빠르게 하려고 캐시로 저장합니다.

### 5.2 왜 자연 파라미터 `(pi, tau)`인가

- 메시지 곱이 덧셈이 됩니다. 사후분포가 `pi = fwd_pi + lik_pi + bwd_pi`, `tau = …`이므로 SQL 표현식 하나로 끝납니다.
- 중립 메시지가 `(0, 0)`이라 `inf`나 `NULL` 없이 저장됩니다(`(mu, sigma)`라면 σ=∞가 필요합니다).
- "곱하고 나누기"(cavity 계산)가 덧셈과 뺄셈이라 증분 갱신이 단순합니다.

### 5.3 스키마 (sqlite로 테스트함, 표준 SQL)

```sql
CREATE TABLE players (player_id INTEGER PRIMARY KEY, key, mu0 REAL, sigma0 REAL);
CREATE TABLE games   (game_id INTEGER PRIMARY KEY, n_teams INTEGER);   -- 시간순 ID
CREATE TABLE teams   (game_id INTEGER, team INTEGER, rank REAL, PRIMARY KEY (game_id, team));
CREATE TABLE appearances (                 -- 팩터그래프 = 이 테이블
    row_id INTEGER PRIMARY KEY,
    game_id INTEGER, team INTEGER, slot INTEGER, player_id INTEGER, weight REAL,
    lik_pi REAL, lik_tau REAL,             -- 경기 → 실력   (EP 필수 상태)
    fwd_pi REAL, fwd_tau REAL,             -- 이전 출현 → 실력 (캐시)
    bwd_pi REAL, bwd_tau REAL              -- 다음 출현 → 실력 (캐시)
);
CREATE INDEX appearances_chain ON appearances (player_id, game_id);   -- 선수 체인
CREATE VIEW skills AS
  SELECT row_id, game_id, player_id,
         (fwd_tau + lik_tau + bwd_tau) / (fwd_pi + lik_pi + bwd_pi) AS mu,
         1.0 / sqrt(fwd_pi + lik_pi + bwd_pi)                       AS sigma
    FROM appearances;
```

- 그래프의 간선(체인 연결)은 저장하지 않습니다. `(player_id, game_id)` 인덱스 순서가 곧 체인입니다.
- 행 크기는 숫자 약 12개, 대략 100바이트입니다. 출현 10억 건이면 약 100GB입니다.

### 5.4 운영 흐름

| 작업 | 하는 일 | 비용 |
|---|---|---|
| **온라인 갱신**(경기 1건 도착) | 행을 추가합니다. 각 선수의 마지막 행에서 `fwd = (fwd·lik) ⊕ τ²`를 구하고, 경기 EP로 `lik`를 씁니다. 결과는 지금의 `TrueSkill.rate`와 같습니다. | O(경기 인원), 인덱스 조회 1회 |
| **스무딩 배치**(야간 등) | 전방/후방 패스를 반복합니다. 웨이브 단위로 `rate_arrays`를 호출해 벡터화합니다. | 스윕당 O(전체 행), 보통 5–9스윕 |
| **제한 스무딩** | `smooth(since=game_id)`: 최근 구간만 읽어 스무딩하고, 그 이전 메시지는 고정합니다. | O(구간 행) |
| **조회** | `skills` 뷰에서 선수의 마지막 행이 현재 실력, 모든 행이 과거 궤적입니다. | SQL 한 번 |

```python
from trueskill.history import History
h = History(env)
h.add_game([['alice'], ['bob']])            # alice 승
h.add_game([['bob'], ['carol']], [0, 0])    # 무승부
h.forward()           # = TrueSkill.rate를 순서대로 적용한 결과
h.smooth()            # TTT 전방/후방 EP
h.save(sqlite3.connect('ratings.db'))
h = History.load(conn, env); h.add_game(...); h.forward()   # 증분
```

### 5.5 도입 시 주의점

- **과거 점수가 바뀝니다.** 스무딩하면 이미 보여 준 레이팅이 소급해서 변합니다. 사용자에게 노출하는 값은 필터 값으로 두고, 스무딩 값은 분석과 매치메이킹 보정용으로 분리하는 편이 안전합니다.
- **수렴 꼬리가 깁니다.** 전체 점수가 함께 이동하는 방향(전역 오프셋)은 사전분포로만 약하게 고정됩니다. 그래서 스윕당 약 0.95배로 천천히 줄어듭니다. 남은 이동량은 25점 척도에서 수 ×1e-3 수준이라, 기본 `tol=1e-3`이면 충분합니다.
- **시간 단위**: 이 프로토타입은 "출현마다 τ²"입니다. 현재 `rate`와 같은 동역학입니다. [TTT07]처럼 연 단위나 일 단위로 묶으려면 같은 기간의 출현이 한 변수를 공유하도록 체인 키를 `(player_id, period)`로 바꾸면 됩니다.
- **[TTT07]의 실제 규모**: 체스 350만 경기, 변수 1170만 개, 메모리 6GB 이하, 10분 이내(Pentium 4)였습니다. 메모리에 올려 배치로 돌리는 방식이 현실적이며, 위 스키마는 그 입출력 형식입니다.

---

## 6. 권장 사항

1. 지적에 대한 답: **"원 논문과 다르게 구현됐다"는 틀렸습니다.** 그래프 보존(TTT)은 정확도를 조금 높이는 *선택적 확장*이며, 비용 대비 효과는 용도에 따라 다릅니다(§2.3).
2. 우선 고칠 것은 D1입니다(이변 경기 FPE). 기존 `TrueSkill.v_win/w_win/v_draw/w_draw`를 `batch`의 안정형 함수로 바꾸면 해결됩니다. 기존 결과와의 차이는 1e-7 수준(D2)이므로 테스트 기대값을 조정해야 할 수 있습니다.
3. 대량 처리(이력 재계산, 리그 정산, 매치메이킹 후보 품질 계산)에는 `trueskill.batch`를 씁니다.
4. 과거 실력 추정이 필요하면 `trueskill.history`의 스키마로 출현 행을 쌓고, 온라인 갱신은 필터로, 스무딩은 배치로 분리합니다.

## 부록: 재현

```bash
pip install numpy scipy mpmath pytest   # almost는 기존 테스트용
python -m pytest -q batchtest.py        # 12개 테스트
python experiments/bench_batch.py
python experiments/filter_vs_smoothing.py
```
