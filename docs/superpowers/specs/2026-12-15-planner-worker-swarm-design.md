# Planner–worker 공격·방어와 군집 기만: 설계

작성 2026-12-15. 대상: TIIS 재투고(마감 2027-01-04). 비교군 설계 문서
(https://claude.ai/artifact/3ko3wqR1JCgzTyPsYbvwYU)의 D7, A2, 묶음 4를 구현하기 위한 설계다.

## 1. 의도

원고의 공격·방어는 "한 턴에 한 번 고르는 에이전트"였다. 실제 LLM 공격 도구(ARTEX)는
플래너가 작업을 나누고 worker가 실행하며 증거를 공유 저장소에 쌓는 구조다. 군집 드론에서는
한 드론에서 얻은 정보(자격증명, 임무 정보)를 다른 드론에 써 보는 것이 자연스러운 공격 경로다.
이번 보강은 이 두 가지를 시뮬레이터 안에 넣어, "구조가 기만의 성패를 바꾸는가"를
공격·방어 양쪽에서 대칭으로 묻는다.

## 2. 목표, 비목표, 실패 조건

- 목표: 공격 A2(planner–worker), 방어 D7(군집 planner–worker), 군집 규모 5/10/20,
  60턴 고정 예산, 비교군 문서의 지표(AUROC, RMST)로 측정.
- 비목표: 실제 도구(Nmap, HTTP 클라이언트) 연결, 실제 MAVLink 통신, SITL(트랙 B 몫).
  행동은 지금의 추상 행동 7개와 기만 기술 5개 그대로다.
- 실패 조건: (1) 기본값에서 원고 실행이 재현되지 않음, (2) planner–worker가 단일 구조보다
  호출을 훨씬 많이 써서 연산량 비교가 깨짐, (3) 정답 라벨(θ)이 어떤 프롬프트에 새어 들어감.

## 3. 접근 방식

| 안 | 내용 | 장단점 |
|---|---|---|
| A. 기존 다중 구조를 키우기 | analyst/operator 2역할에 역할만 더 붙임 | 빠르지만 플래너·공유 저장소가 없어 ARTEX와 다르다 |
| **B. planner–worker를 우리 skill 묶음으로 (선택)** | 플래너가 K턴마다 표적과 worker를 고르고, worker는 자기 skill 묶음 안에서만 행동을 고른다. 공유 저장소(blackboard)에 증거를 쌓는다 | ARTEX 구조와 같고 기존 행동·기술을 그대로 쓴다. 코드량 중간 |
| C. 범용 에이전트 프레임워크 도입 | LangGraph 등 외부 프레임워크 | 의존성·재현성 부담, 마감 안에 검증 어려움 |

민성 결정(12/15): B. "worker는 우리 구조의 skill들로 만든다".

## 4. 설계

### 4.1 공유 저장소 (Blackboard)
에피소드마다 하나. 공격용과 방어용을 따로 둔다(서로 읽지 못함).
- 공격 blackboard: 표적별 행동·응답(wire)·판단(p_honey)·얻은 정보, 확보한 자격증명 목록, 현재 계획.
- 방어 blackboard: 허니드론별로 공격자에게 보여 준 것(기술, 흘린 자격증명 id, 임무 정보), 군집 커버스토리.
- 정답 라벨 θ는 어느 쪽에도 없다. 시뮬레이터만 안다.

### 4.1b ARTEX 원형과의 대응 (민성의 ARTEX v0.3.15 구조 노트, 2026-11-05 기준)

| ARTEX | 이 테스트베드 |
|---|---|
| goals (시작 시 1회, 목표·범위 분해) | 에피소드 시작 시 목표 문장 고정(실제 드론 장악·정보 탈취). LLM 호출 없음 |
| planner (유일한 intent 생성자, 새 fact 기록 시 깨어남) | 공격 플래너. 새 fact(새 응답 유형, 새 자격증명, p_honey 0.3 이상 변화)가 기록될 때 깨어남. 상한: 4턴에 1회 이상은 호출하지 않음 |
| worker (열린 intent 하나 수행, fact 기록, 방향 결정 안 함) | skill worker. 플래너의 intent 하나를 자기 skill 묶음으로 수행하고 fact를 기록 |
| Asset Graph(전역) + Exploration Graph(계보) | blackboard의 assets(표적·자격증명)와 lineage(fact → 그 fact를 근거로 만든 intent) |
| skills(SKILL.md 주입) | 행동 7개·기만 기술 5개를 skill 묶음으로 등록(registry) |

계보 덕분에 "허니에서 얻은 가짜 fact가 후속 intent를 몇 개 낳았나"(가짜 정보 활용도)를 직접 셀 수 있다.
이것을 행동 단계(3단계) 지표로 쓴다. worker 수(1 또는 3)는 ARTEX 기본값 3을 기본으로 하고,
1은 탐색 셀로만 둔다.

### 4.2 공격 A2: planner + skill worker
- Planner(LLM): 새 fact가 기록될 때 호출(위 표), 최소 간격 4턴. blackboard 요약을
  보고 {표적, worker, 목표 한 줄, 이 표적이 허니일 확률}을 낸다. 이탈(disengage)은 플래너만 결정.
- Worker(LLM, 매 턴): 자기 skill 묶음 안에서 행동 하나와 짧은 관찰, p_honey를 낸다.
  - Recon worker: passive_listen, http_probe, signature_check
  - Exploit worker: command_inject, credential_replay
  - Lateral worker: companion_lateral, credential_replay(다른 표적에서 얻은 자격증명 사용)
- 호출 수: 턴당 worker 1 + 플래너(이벤트 구동, 최대 0.25). 단일(1)과 자기검토(2) 사이다. 역할별 호출·토큰을 장부로 남겨 비교에 쓴다.

### 4.3 방어 D7: 군집 planner + 허니드론 worker
- Swarm planner(LLM): K턴마다 방어 blackboard를 보고 군집 커버스토리를 갱신한다.
  커버스토리 = {가짜 임무 id, 허니드론별 역할(정찰·중계·감시), 공용 가짜 자격증명 풀}.
- Worker(LLM, 허니드론마다, 해당 드론이 공격받은 턴에만): 커버스토리와 이번 공격 행동을 보고
  기만 기술 5개 중 하나를 고른다. 기존 TacticalDefender 프롬프트에 커버스토리 줄만 더한다.
- 호출 수: 공격받은 턴당 1 + 군집 전체에 K턴마다 1.

### 4.3b 검증자 (LLM 아님)
- 방어 검증자: 방어 blackboard에서 허니드론끼리 서로 다른 이야기를 했는지(임무 id, 자격증명, 역할)
  규칙으로 세어 `narrative_conflicts`로 기록한다. LLM 호출이 없어 연산량 비교에 영향이 없다.
- 공격 쪽 "재계획 시점"은 별도 critic 호출 대신 worker의 p_honey가 0.3 이상 바뀌면 플래너를 즉시 부르는 규칙으로 둔다.

### 4.4 군집 상호작용: 자격증명 일관성
군집 기만의 핵심 새 장치다.
- 허니드론 X가 credential_leak로 흘린 자격증명은 id를 가진다(공격 blackboard에 저장).
- 공격자가 그 id로 다른 표적 Y에 credential_replay/lateral을 하면:
  - Y가 실제 드론: 실패(침해 진척 없음). 실제 자격증명이면 지금처럼 침해 진척.
  - Y가 허니드론이고 커버스토리의 공용 풀에 그 id가 있음: "성공"처럼 보이는 가짜 응답.
  - Y가 허니드론인데 풀에 없음: `credential_mismatch` 꼬리표(새 cue). 군집이 말을 맞추지 못했다는 증거.
- D5(개별 LLM)와 D4(규칙)에는 커버스토리가 없으므로 풀은 각 허니드론 자기 것뿐이다.
  그래서 "군집 조정의 가치"가 D7 대 D5의 차이로 측정된다.

### 4.5 군집 규모와 위상
- 노드 5(원고: 실제 2, 허니 2, GCS 1) / 10 / 20, 허니 비율 40% 고정.
- 위상은 기존 fanet 설정(star, 통신 반경)을 쓰고, 10·20개에서는 이미 있는 mesh 또는 cluster 위상으로 바꿔 경로 수(hops)가 생기게 한다(fanet/topology.py).
- 공격자는 불투명 id(d0…)만 본다. 배치와 섞기는 시드로 정한다.

### 4.6 에피소드 규칙 (모든 새 셀)
- 고정 예산 60턴. 판정·이탈로 에피소드가 끝나지 않는다(표적만 바뀐다).
- 표적 선택: A1은 기존 routing, A2는 플래너가 고른다. 대상 선택 전략은 별도 모듈로 분리한다.
- 지표: 비교군 문서의 주 지표(공격자 판별력 AUROC, 첫 실제 침해까지 RMST)에 더해
  공격 비용 전환율(공격 비용 중 허니에 쓴 비율), 노드 간 서사 모순 수, 가짜 정보 재사용 횟수를 기록한다.
- 실제 드론 침해 임계값은 그대로. 침해된 실제 드론은 "침해됨"으로 남고 공격은 다른 표적으로 간다.

### 4.7 코드 구조 (소프트웨어 공학)
- `core/agents/protocols.py`: `AttackerPolicy`, `DefenderPolicy`, `Blackboard` 타입(Protocol·dataclass).
  기존 단일·다중·기준선이 모두 이 인터페이스를 만족하게 한다(동작 변경 없음).
- `core/agents/registry.py`: 이름 → 생성자. run.py의 if 분기를 대체.
- `core/agents/planner_worker/`: `attacker.py`, `defender.py`, `blackboard.py`, `prompts.py`.
- `core/swarm/`: 군집 배치, 커버스토리, 자격증명 원장(ledger).
- `experiments/*.yaml`: 셀 목록, 시드, 가설, 확증 비교, 제외 규칙을 한 파일에. `revision/run_spec.py`가 읽어 실행.
  실행 전에 파일 해시를 기록해 사전 등록 증거로 쓴다.
- 브랜치: `revision/planner-worker`(revision/track-a에서 분기). 회귀 테스트로 기존 기록 형식과
  기본값 재현을 먼저 고정한 뒤 새 구조를 더한다.
- 테스트: 모든 새 모듈은 FakeLLM으로 테스트 먼저(TDD). θ 비노출 테스트(모든 프롬프트에 정답 문자열 없음),
  호출 수 테스트, 기본값 재현 테스트(원고 셀의 기록 형식과 동일).
- 기존 동작은 기본값에서 그대로 유지한다.

## 5. 정해진 것과 내 판단

- 민성 결정: 접근 B, worker = 우리 skill 묶음, 35B 추가.
- 내 판단(문서 검토 때 고칠 수 있음): 예산 60턴, K=4, 군집 5/10/20, 커버스토리 = 가짜 임무 + 공용
  자격증명 풀, 35B는 공격자에만(방어는 기체 탑재 현실성상 7B), 35B thinking은 카드 결정에 따름.

## 6. 일정

| 날짜 | 일 |
|---|---|
| 12/15–12/16 | 인터페이스·registry·blackboard, 60턴 규칙, 오라클 D8·스크립트 공격자 A0 |
| 12/17–12/18 | A2, D7, 자격증명 원장, 군집 배치 |
| 12/19 | experiments/*.yaml 사전 등록, 시험 실행 |
| 12/20–12/27 | 본 실행(약 590 에피소드), 중간 점검 |
| 12/28–01/03 | 분석, 원고·답변서 |
