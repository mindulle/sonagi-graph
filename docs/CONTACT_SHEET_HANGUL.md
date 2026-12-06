# 콘택트 시트 한글 두부(▯) 회귀 (GRAPH-143)

`entry_pack` HITL 리허설에서 **개별 렌더 PNG는 한글이 또렷했는데**
`contact-sheet.png`만 모든 한글이 두부(▯▯)로 떨어졌다. 원인은 렌더 파이프라인이
아니라 시트를 합성하는 Pillow 글꼴 선택이었다.

## 원인

`graphs/profiles/contact_sheet.py`는 `board._load_font()`로 글꼴을 고른다.
후보 목록은 `/usr/share/fonts/...`의 나눔/노토 파일을 먼저 보지만, 리허설
컨테이너에는 **호스트 폰트 마운트가 없었다**(`docker run`으로 띄운 임시 스택).
파일이 하나도 없으면 Pillow 기본 글꼴(`ImageFont.load_default`)로 떨어지고,
그 글꼴(Aileron)에는 한글 글리프가 없다 → 전부 ▯.

`font_fallback` 플래그는 `None`일 때만 True라, 기본 글꼴로 떨어져도 로그상
"폰트 있음"처럼 보였다. 그래서 두부가 **조용히** 지나갔다.

실측(이미지 안, 폰트 없음):

```
{"font": "pillow-default", "font_fallback": true, "hangul_ok": false}
```

## 고침

1. **글꼴 선택이 한글을 그릴 수 있는지 먼저 본다.**
   `board._font_covers_hangul()`이 fontTools cmap으로 `가힣숙소린넨` 포함 여부를
   확인하고, 한글 지원 후보를 ASCII 전용(DejaVu/Liberation) 후보보다 **앞세운다**.
2. **이미지에 나눔 글꼴을 넣는다.** `langgraph.json`의 `dockerfile_lines`에
   `fonts-nanum` 설치를 추가한다. 호스트 마운트가 없는 런타임(리허설·CI)에서도
   한글이 산다.
3. **사후 검사로 드러낸다.** `board.font_covers(font, text)`가 실제로 그린 문자열을
   두부 글리프(U+10FFFD)와 비교한다. `contact_sheet.compose()`는 결과에
   `hangul_ok`·`hangul_texts`·`tofu_texts`를 남기고, 두부면 stderr에 경고한다.
   더 이상 `font_fallback: false`인데 ▯인 상태가 조용히 통과하지 않는다.

## 검증

- `test_contact_sheet.py::test_contact_sheet_renders_hangul_without_tofu` —
  한글 제목·라벨·브리프를 그려 `hangul_ok is True`, `tofu_texts == []` 확인.
- `test_contact_sheet_hangul_detection_flags_ascii_only_font` — ASCII 전용
  글꼴만 있으면 `hangul_ok is False`로 드러나는지 확인.
- `test_font_covers_detects_hangul_glyphs` — cmap 판정 자체.
- `scripts/verify_contact_sheet_hangul.py` — 두 장(정상/두부)을 만들어 눈으로
  비교하는 증명 PNG를 생성한다.
- CI(`.github/workflows/ci.yml`)는 `fonts-nanum`을 설치해 테스트가 실제 렌더
  경로를 검증하게 한다.

## 증명 PNG

![contact sheet 한글 전후](assets/contact-sheet-hangul.png)

위: 나눔 글꼴이 있을 때(정상 한글). 아래: ASCII 전용 글꼴일 때(▯ 두부).
같은 입력·같은 레이아웃이라 라벨 밴드만 다르다. 재생성:

```bash
python3 scripts/verify_contact_sheet_hangul.py --out /tmp/contact-sheet-proof
```
