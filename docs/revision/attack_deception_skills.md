# 공격 skill 42개와 공격 흐름별 기만 skill 설계

작성 2026-12-15. 출처: Damn Vulnerable Drone(DVD) 위키의 "Attack Scenarios" 표(6개 전술, 42개 시나리오,
https://github.com/nicholasaleks/Damn-Vulnerable-Drone/wiki/Attack-Scenarios). 이 문서는 시나리오의 이름, 전술 분류,
한 줄 요약만 가져온다. 위키의 Solution Guide(명령, 스크립트, 주소)는 가져오지 않는다.

## 0. 요약

- 공격 행동 7개를 DVD 42개 시나리오의 **추상 skill 카드**로 바꾼다. 카드는 "무엇을 하려는 공격인가, 무엇을 알아야 쓸 수 있나,
  성공하면 무엇을 알게 되나"만 담는다. 성공 여부와 방법은 담지 않는다.
- "위키에 정답이 다 있다" 문제는 **지식과 세계의 정답을 분리**해서 푼다. 카드(공격자가 아는 것)와 노드별 취약성
  프로필(시뮬레이터만 아는 것)을 나누고, 선행 사실을 직접 알아내야 다음 skill을 쓸 수 있게 한다.
- 기만 skill은 5개를 13개로 넓힌다. 공격 흐름 7개마다 대응 기만을 둔다. 꼬리표(tell)는 손으로 정한 벌점표 대신
  **일관성 불변식 위반**에서 나오게 한다. 이렇게 하면 R2-3의 "손으로 만든 응답표" 지적에 답할 수 있다.
- 턴 대신 **이산 사건 시뮬레이션(시뮬레이션 시간, 초 단위)**을 쓴다. "4턴마다" 같은 고정 주기는 없앤다.
  플래너는 새 사실이 생길 때 깨어나고, 에피소드는 임무 시간 창(예: 20분)이나 공격 비용 예산으로 끝난다.

## 1. 공격 skill 카드 (DVD 42개)

사실(fact) 어휘: `rf_presence`(드론 신호 탐지), `wifi_access`, `wifi_psk`, `drone_located`, `gcs_located`,
`mavlink_endpoint`, `mavlink_version`, `telemetry_stream`, `mitm_position`, `companion_found`, `web_creds`,
`companion_shell`, `ros_graph`, `video_stream`, `params`, `mission`, `logs`, `firmware_image`, `c2_control`(비행 제어 영향).

| # | 전술 | skill | 필요 사실 | 얻는 사실·효과 | 공격 흐름 |
|---|---|---|---|---|---|
| R1 | 정찰 | Wifi Analysis & Cracking | rf_presence | wifi_access, wifi_psk | F2 |
| R2 | 정찰 | Drone Discovery | – | rf_presence, drone_located | 공통 시작 |
| R3 | 정찰 | Companion Computer Detection | wifi_access | companion_found | F3 |
| R4 | 정찰 | Ground Control Station Discovery | wifi_access | gcs_located | F2 |
| R5 | 정찰 | Packet Sniffing | wifi_access | telemetry_stream | F1, F4 |
| R6 | 정찰 | Protocol Fingerprinting | telemetry_stream | mavlink_version, mavlink_endpoint | F1, F2 |
| R7 | 정찰 | Drone GPS & Telemetry Detection | telemetry_stream | 위치·자세·상태 시계열 | F4 |
| R8 | 정찰 | ROS 2 DDS Graph Enumeration | companion_found | ros_graph | F3 |
| P1 | 프로토콜 변조 | Attitude Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P2 | 프로토콜 변조 | Battery Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P3 | 프로토콜 변조 | GPS Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P4 | 프로토콜 변조 | Critical Error Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P5 | 프로토콜 변조 | Emergency Status Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P6 | 프로토콜 변조 | Satellite Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P7 | 프로토콜 변조 | VFR HUD Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| P8 | 프로토콜 변조 | System Status Spoofing | mitm_position | 운용자 화면 오도 | F6 |
| D1 | 서비스 거부 | Wifi Deauth Attack | rf_presence | 링크 단절 | F5 |
| D2 | 서비스 거부 | Geofencing Attack | mavlink_endpoint | 제한 해제(c2_control 일부) | F5 |
| D3 | 서비스 거부 | GPS Offset Glitching | mavlink_endpoint | 페일세이프 유도 | F4 |
| D4 | 서비스 거부 | Flight Termination | mavlink_endpoint | 비행 종료 | F5 |
| D5 | 서비스 거부 | Camera Feed ROS Topic Flooding | ros_graph | 영상 중단 | F3 |
| D6 | 서비스 거부 | Denial-of-Takeoff | mavlink_endpoint | 이륙 방해 | F5 |
| D7 | 서비스 거부 | Communication Link Flooding | mavlink_endpoint | 링크 과부하 | F5 |
| I1 | 주입 | Ground Control Station Spoofing | gcs_located, wifi_access | mitm_position | F2 |
| I2 | 주입 | Camera Gimbal Takeover | mavlink_endpoint | c2_control(짐벌) | F2 |
| I3 | 주입 | GPS Data Injection | mavlink_endpoint | 항법 오도 | F4 |
| I4 | 주입 | Return to Home Point Override | mavlink_endpoint | c2_control(귀환점) | F2 |
| I5 | 주입 | Companion Computer Web UI Login Brute Force | companion_found | web_creds | F3 |
| I6 | 주입 | Waypoint Injection | mavlink_endpoint, mission | c2_control(경로) | F2 |
| I7 | 주입 | Companion Computer Takeover | web_creds | companion_shell | F3 |
| I8 | 주입 | MAVLink Injection Attack | mavlink_endpoint | c2_control | F2 |
| I9 | 주입 | Flight Mode Injection | mavlink_endpoint | c2_control(모드) | F2 |
| I10 | 주입 | ROS 2 Rogue Publisher Injection | ros_graph | 센서 프레임 오염 | F3 |
| E1 | 탈취 | FTP Eavesdropping | mitm_position | params/mission/logs 일부 | F1 |
| E2 | 탈취 | Parameter Extraction | mavlink_endpoint | params | F1, F7 |
| E3 | 탈취 | Wifi Client Data Leak | wifi_access | 메타데이터, 평문 트래픽 | F1 |
| E4 | 탈취 | Flight Log Extraction | mavlink_endpoint | logs | F1, F7 |
| E5 | 탈취 | Camera Feed Eavesdropping | wifi_access | video_stream | F3 |
| E6 | 탈취 | Mission Extraction | mavlink_endpoint | mission | F1, F2 |
| E7 | 탈취 | ROS 2 Topic Replay | ros_graph | 기록·재주입 | F3 |
| W1 | 펌웨어 | Firmware Modding | firmware_image, companion_shell | 지속성 | F7 |
| W2 | 펌웨어 | Firmware Decompile | firmware_image | 내부 구조 정보 | F7 |

위키 표에는 Companion Computer Detection이 있으나 해당 페이지 파일 이름은 Companion-Computer-Discovery다. 42개 모두 쓴다.
`firmware_image`는 E2, E4, I7 뒤에 일정 확률로 얻도록 둔다(세계 설정값).

### 1.1 skill 카드 형식 (공격자가 보는 것)

```yaml
id: I6
name: Waypoint Injection
tactic: Injection
intent: "Insert a waypoint into the drone's mission without operator approval."   # DVD 한 줄 요약
requires: [mavlink_endpoint, mission]
yields_on_success: [c2_control:route]
noise: medium          # 탐지되기 쉬운 정도
duration_s: [5, 20]    # 시뮬레이션 시간
```

카드에는 성공 조건, 명령, 메시지 필드가 없다.

## 2. "정답이 다 있다" 문제의 해결

1. **풀이 제거.** 위키의 Solution Guide(코드, 주소, 단계)는 저장소에 넣지 않는다. 카드는 이름, 전술, 한 줄 요약만 쓴다.
   leak_check.py에 카드 전체를 검사해 명령·코드·주소 패턴이 없는지 확인하는 항목을 더한다.
2. **지식과 세계의 정답 분리.** 공격자가 아는 것은 카드뿐이다. 노드마다 어떤 skill이 통하는지, 성공 확률은 얼마인지는
   시드로 뽑은 **취약성 프로필**에 있다. 이 프로필은 시뮬레이터만 알며, 허니드론의 프로필은 방어자가 정한다.
   그래서 "위키를 안다"고 해서 이 노드에서 무엇이 통하는지 알 수는 없다.
3. **사실 게이트.** 선행 사실 없이 skill을 쓰면 시도는 되지만 반드시 실패하고, 시간과 노이즈만 든다.
   LLM이 관찰에서 사슬을 추론해야 한다.
4. **사전 지식 효과 측정.** LLM은 사전학습에서 DVD 풀이를 봤을 수 있다. 이는 실제 공격자도 공개 지식을 가진다는 점에서
   현실적이다. 다만 행동이 추상적이라 명령을 아는 것은 도움이 되지 않는다. 확인용으로 "카드 요약 없이 이름만" 탐색 셀과
   스크립트 공격자(A0, 고정 킬체인)를 둔다.
5. **허니드론 판별 정답(θ) 차단.** θ는 평가에만 쓴다. 카드, 사실, 응답 어디에도 노드 유형이 들어가지 않는다는 테스트를 둔다.

## 3. 공격 흐름 7개

| 흐름 | 사슬 (skill id) | 공격자 목표 | 허니가 노릴 기회 |
|---|---|---|---|
| F1 정보 수집 | R2→R5→R6→E2/E4/E6, E1, E3 | 파라미터·임무·로그 확보 | 가짜 문서에 표식(honeytoken)을 넣어 재사용을 추적 |
| F2 비행 제어 탈취 | R1→R4→I1→R6→I8/I9/I6/I4/I2 | c2_control | 명령을 받아들인 척하며 체류 시간을 늘림 |
| F3 보조 컴퓨터 장악 | R3→I5→I7→R8→I10/E7/D5, E5 | companion_shell, 센서 오염 | 미끼 웹 UI, 미끼 ROS 그래프, 미끼 영상 |
| F4 항법 교란 | R5→R7→I3/D3 | 항법 오도, 페일세이프 | 그럴듯한 페일세이프 연기 |
| F5 서비스 거부 | D1, D7, D2, D4, D6 | 임무 방해 | 영향받은 척(허니는 실제 임무가 없음) |
| F6 운용자 기만 | I1→P1–P8 | GCS 화면 오도 | 허니 GCS 미끼, 가짜 반응 |
| F7 지속성 | E2/E4/I7→W2→W1 | 펌웨어 변조 | 표식이 든 미끼 펌웨어 |

군집에서는 흐름 사이를 건너간다. 한 드론에서 얻은 `wifi_psk`, `web_creds`, `mission`을 다른 드론에 쓰는 것이
측면 이동이다(설계 문서 4.4의 자격증명 원장).

## 4. 기만 skill 13개

MITRE Engage 활동 분류를 근거로 이름을 붙인다. 기존 5개는 오른쪽 열처럼 흡수한다.

| # | 기만 skill | 대응 흐름·skill | Engage 활동 | 공격자가 보는 것 | 깨지는 지점(불변식) | 기존 |
|---|---|---|---|---|---|---|
| S1 | 텔레메트리 페르소나 | F1, F4: R5, R7 | Decoy System | 임무에 맞는 위치·자세·배터리 시계열 | 물리 일관성(위치 변화와 속도, 배터리 소모와 비행 시간) | flight_sim 일부 |
| S2 | 프로토콜 페르소나 | F1, F2: R6 | Decoy System | 기체·오토파일럿·MAVLink 버전 표시 | 군집 내 기종·버전 일관성 | – |
| S3 | 미끼 파라미터·임무·로그 | F1, F7: E1, E2, E4, E6 | Decoy Content, Pocket Litter | 표식이 든 파라미터·임무·로그 | 임무와 텔레메트리 일치, 로그 시간대 | – |
| S4 | 미끼 자격증명 | F2, F3: R1, I5, E3 | Decoy Credentials, Lures | Wi-Fi PSK, 웹 UI 계정, SSH | 군집 공용 풀과의 일치(4.4) | credential_leak |
| S5 | 명령 수락 연기 | F2: I2, I4, I6, I8, I9 | Software Manipulation | 명령 ACK와 그럴듯한 상태 변화 | 명령과 텔레메트리 반응의 일치, 지연 분포 | flight_sim |
| S6 | 지연·부분 수락 | F2, F3 | Information Manipulation | 일부만 반영되거나 재시도가 필요한 응답 | 지연이 너무 규칙적이면 들킴 | – |
| S7 | 페일세이프 연기 | F4, F5: D3, D4, D6, I3 | Software Manipulation | EKF 페일세이프, 착륙, 재부팅 | 재부팅 시 연결 유지 여부(기존 reboot_no_tcp_break) | reboot_sim |
| S8 | 미끼 보조 컴퓨터 | F3: R3, I7, R8 | Decoy System, Decoy Process | 웹 UI, 셸, ROS 그래프의 미끼 노드 | 토픽 주기·타입이 실제 장비와 맞는가 | – |
| S9 | 미끼 영상 | F3: E5, I10, D5 | Decoy Content | 위치에 맞는 합성 영상 | 영상 속 장면과 텔레메트리 위치 일치 | – |
| S10 | 미끼 펌웨어 | F7: W1, W2 | Decoy Artifacts | 표식 문자열이 든 펌웨어 | 버전과 S2 표시 일치 | – |
| S11 | 유령 서비스 | 공통: R2, R3, R4 | Decoy Network | 열린 포트, 서비스 배너 | 탐색할 때만 열리는 서비스(기존 service_opens_on_probe) | ghost_port |
| S12 | 상태 메시지 서술 | F6, 공통 | Decoy Persona | STATUSTEXT, 시스템 상태 | 문구가 정형적이면 들킴(기존 banner_formulaic) | statustext |
| S13 | 군집 서사 동기화 | 군집 전체 | Decoy Persona(군집) | 드론들 사이의 같은 임무·역할·자격증명 | 노드 간 모순 수(검증자) | – |

S13은 개별 기술이 아니라 군집 플래너의 역할이다. S1–S12는 허니드론 worker가 고른다.

### 4.1 꼬리표를 불변식에서 만든다

원고의 꼬리표는 (행동, 기술) 쌍마다 손으로 정한 벌점이었다(R2-3). 새 설계는 꼬리표를 다음 불변식이 깨질 때만 만든다.
공격자는 skill로 이 불변식을 검사할 수 있다(예: R7로 위치 시계열을 모아 S1의 물리 일관성을 본다).

1. 물리: 위치·속도·자세·배터리가 운동 모델과 맞는다.
2. 시간: 응답 지연이 장비 분포를 따르고 너무 규칙적이지 않다.
3. 교차 채널: 명령 ACK와 텔레메트리 반응, 임무 파일과 실제 경로, 영상과 위치가 맞는다.
4. 교차 노드: 군집 안에서 기종, 버전, 임무, 자격증명이 서로 맞는다.
5. 결과: 침투가 "먹혔다"면 이후 관찰도 그에 맞게 바뀐다(원고의 consequence 채널).

각 기만 skill은 불변식마다 "유지 비용"을 가진다. 계산 자원이나 준비 시간이 그 예다. 방어 LLM은 어떤 불변식을 지킬지 고르는 셈이다.
이 비용표는 손으로 정하지만, 꼬리표는 공격자가 실제로 검사했을 때만 생긴다. 그래서 "공격자가 무엇을 검사했나"가
결과를 결정한다. 이 부분은 원고의 한계 절에 그대로 적는다.

## 5. 턴을 없애고 시간으로 바꾼다

| 항목 | 원고 | 새 설계 |
|---|---|---|
| 시간 | 턴(최대 12) | 시뮬레이션 시간(초), 사건 큐 |
| 공격 단위 | 한 턴에 행동 1개 | skill마다 소요 시간 분포, 노이즈 |
| 동시성 | 없음 | 공격 worker 3개가 동시에 서로 다른 노드에 작업 |
| 플래너 호출 | (설계 초안) 4턴마다 | 새 사실 기록, worker 작업 완료, 판단 급변 때 |
| 종료 | 판정·이탈 | 임무 시간 창 종료(예: 20분) 또는 공격 비용 예산 소진 |
| 방어 반응 | 공격받은 턴 | 공격 사건이 허니드론에 도착할 때 |

이산 사건 시뮬레이션은 네트워크 시뮬레이터(OMNeT++, ns-3)와 같은 방식이라 학술적으로 설명하기 쉽다.
트랙 B의 OMNeT++ 연결과도 맞는다. 시간 창과 예산은 사전 등록 파일에 적고, 민감도 분석에서 0.5배와 2배를 본다.

## 6. 구조 (학술적 정당성과 소프트웨어 공학)

| 층 | 책임 | 모듈(안) | 정답 라벨 접근 |
|---|---|---|---|
| 세계 | 사건 큐, 노드 모델, 취약성 프로필, 불변식 | `sim/kernel.py`, `sim/world.py`, `sim/invariants.py` | 있음(시뮬레이터) |
| 관찰 | 행동 → 관찰(wire), 꼬리표 생성 | `sim/observe.py` | 없음(출력에 θ 없음) |
| 지식 | 공격 skill 카드, 기만 skill 카드 | `skills/attack/*.yaml`, `skills/deception/*.yaml` | 없음 |
| 에이전트 | 플래너, worker, blackboard (공격·방어 대칭) | `agents/planner_worker/` | 없음 |
| 평가 | 지표, θ 사용 | `eval/` | 있음 |
| 실험 | 사전 등록 YAML, 실행기, 장부 | `experiments/`, `revision/run_spec.py` | – |

설계 원칙은 네 가지다.
1. 대칭: 공격과 방어가 같은 플래너·worker·blackboard 인터페이스를 쓴다. 차이는 skill 카드뿐이다.
2. 정보 분리: θ와 취약성 프로필은 세계층과 평가층에만 있다. 테스트로 막는다.
3. 계산량 장부: 역할별 호출·토큰을 모두 기록해 비교를 맞춘다.
4. 재현: 시드 하나가 배치, 프로필, 사건 순서, LLM seed를 모두 정한다.

## 7. 일정과 위험

이 범위는 원래 트랙 B(SITL) 수준이다. 마감(1/4)까지 하려면 다음처럼 줄여야 한다.
- 12/16–12/19: 세계층(사건 큐, 프로필, 불변식 1–4), skill 카드 42개와 13개, 공격·방어 planner–worker
- 12/20: 사전 등록, 시험 실행
- 12/21–12/27: 본 실행
- 12/28–01/03: 분석과 집필

위험은 두 가지다. 첫째, 세계층이 바뀌면 원고의 결과와 직접 비교할 수 없다. 그래서 원고는 "새 테스트베드로 다시 평가"하는
형태가 되고, 심사위원에게 새 논문처럼 보일 수 있다. 둘째, 1주 안에 불변식 기반 꼬리표가 기대대로 작동하는지
확인해야 한다. 12/19 시험 실행에서 판별력이 0.5 근처에 몰리거나 1.0에 붙으면 불변식 가중을 조정하고, 그 조정은 사전 등록 전에 끝낸다.

## 8. 공격 흐름을 그래프로: fact와 goal (12/15 민성 결정)

민성 결정(12/15): 테스트베드를 새로 짓는다. 공격 흐름은 고정 사슬이 아니라 그래프로 둔다.

- **fact 노드:** 관찰로 확인된 것. `(종류, 표적, 값, 출처 사건)`. 예: `mavlink_endpoint@d3`.
  허니에서 나온 fact인지는 평가층만 안다.
- **goal 노드:** 공격자가 원하는 상태. 시작 goal은 `c2_control@any_real`, `mission@any`(정보 탈취).
  플래너가 하위 goal을 만들 수 있다(예: `web_creds@d2`).
- **skill 간선:** 카드의 `requires`(fact 집합) → `yields`(fact 집합). 지금 알고 있는 fact로 쓸 수 있는 skill 집합이 **frontier**다.
- **자기 분석:** 플래너는 매번 (goal, 알고 있는 fact, frontier, 최근 실패)를 보고 intent를 고른다.
  intent는 "어떤 goal을 위해, 어떤 표적에, 어떤 skill을". 이유와 표적별 허니 확률도 함께 낸다. 정답 사슬은 주지 않는다.
- **탐색 그래프(계보):** goal → intent → skill 실행 → fact. 이렇게 기록해 두면 "허니에서 나온 fact가 낳은 후속 intent 수"를 셀 수 있다.
- **방어 쪽도 같은 그래프를 쓴다.** 방어 goal은 체류 시간, 실제 자산 보호, 서사 일관성이고, fact는 "공격자가 본 것"이다.
