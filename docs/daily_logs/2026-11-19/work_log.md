# Work Log — 2026-11-19

## Goals
- 운영 frontend Nginx의 CVE-2026-123007 영향 조건 확인과 수정 버전 적용.

## Completed work
- **Files changed:** `services/frontend/Dockerfile`, `HANDOFF.md`, 이 작업 로그.
- **Key changes:** runtime base를 `nginx:1.27-alpine`에서 `nginx:1.30.7-alpine`으로 고정. frontend만 rebuild 후 기존 두 compose 파일로 `up -d --no-deps frontend` 실행.
- **Effect:** 이 배포 머신에서 frontend Nginx 1.27.5 → 1.30.7, healthy 및 `/` 200 확인. 기존 설정은 HTTP/2 미사용이라 해당 CVE 공격 조건이 없었지만 취약 바이너리도 제거.
- **Verification:** 새/실행 이미지 `nginx -t` 통과, Compose 구성 검사 통과, TypeScript·Vite 빌드 통과, 재빌드 전후 정적 파일 전체 SHA-256 목록 일치. 실행 바이너리 1.30.7 및 healthy 확인. 로그의 신규 emerg/alert/worker signal crash 없음.
- **Rollback:** 저장소 외부에 기존 Dockerfile·정적 파일 해시와 이전 이미지 태그를 보관. 실제 접속/배포 경로는 공개 저장소에 기록하지 않음.

## Issues found
- **Problem / cause:** 구버전 runtime Nginx 기반 이미지가 계속 배포됨.
- **Resolution / outcome:** 공식 수정 stable 1.30.7로 고정·교체, 설정·기존 자산 유지.
- **Separate finding:** `npm ci`가 의존성 취약점 13건(중간 3, 높음 8, 치명적 2)을 보고. 개별 영향 분석은 미실시, 이 Nginx 패치와 별도 후속 항목.

## Decisions
- 사용자는 운영 Nginx CVE 확인·조치를 요청함. stable 1.30.7로 최소 수정하고 앱 코드·기능 변경은 하지 않음.
- 공식 근거: https://nginx.org/en/security_advisories.html 및 https://ubuntu.com/security/CVE-2026-123007 .
- 인접 Dockerfile/compose의 Nginx 참조를 검색해 같은 구버전 runtime 참조가 추가로 없음을 확인. 기존 1.27 선언의 blame은 `ab21277ec`.

## Next steps
- npm audit 13건의 직접·간접 의존성 및 실제 영향 별도 점검.
- 다음 Nginx 보안 릴리스 시 고정 runtime 버전 갱신.
