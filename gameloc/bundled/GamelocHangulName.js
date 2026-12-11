//=============================================================================
// GamelocHangulName.js  (자동번역기가 넣은 플러그인 · RPG Maker MV / MZ 공용)
//=============================================================================
/*:
 * @target MV MZ
 * @plugindesc 이름 입력 화면에서 한글을 쓸 수 있게 합니다 (자동번역기).
 * @author Gameloc
 * @help
 * 이름 입력 화면에서
 *  - 화면 자판 첫 쪽이 한글 자모(ㄱㄴㄷ… ㅏㅑㅓ…)로 바뀌고, 고르는 대로 글자가 조합됩니다.
 *    원래 자판(가나·영문)은 [전환] 으로 넘기면 그대로 있습니다.
 *  - 지우기(취소 키)는 자모 하나씩 지웁니다 (한 → 하 → ㅎ).
 * 게임의 키 입력은 건드리지 않습니다(오래된 NW.js 게임에서도 똑같이 동작).
 * 엔진 파일은 건드리지 않습니다. 이 파일과 plugins.js 의 한 줄을 지우면 원래대로입니다.
 */
(function () {
  "use strict";

  // ── 한글 조합 ──────────────────────────────────────────────────────────
  var CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ";
  var JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ";
  var JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ",
              "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"];
  var JONG_PAIR = { "ㄱㅅ": "ㄳ", "ㄴㅈ": "ㄵ", "ㄴㅎ": "ㄶ", "ㄹㄱ": "ㄺ", "ㄹㅁ": "ㄻ", "ㄹㅂ": "ㄼ",
                    "ㄹㅅ": "ㄽ", "ㄹㅌ": "ㄾ", "ㄹㅍ": "ㄿ", "ㄹㅎ": "ㅀ", "ㅂㅅ": "ㅄ" };
  var JUNG_PAIR = { "ㅗㅏ": "ㅘ", "ㅗㅐ": "ㅙ", "ㅗㅣ": "ㅚ", "ㅜㅓ": "ㅝ", "ㅜㅔ": "ㅞ", "ㅜㅣ": "ㅟ", "ㅡㅣ": "ㅢ" };

  function isCho(c) { return c.length === 1 && CHO.indexOf(c) >= 0; }
  function isJung(c) { return c.length === 1 && JUNG.indexOf(c) >= 0; }
  function isJamo(c) { return typeof c === "string" && (isCho(c) || isJung(c)); }
  function split(c) {          // 완성된 글자 → [초, 중, 종] 번호, 아니면 null
    var n = c ? c.charCodeAt(0) - 0xAC00 : -1;
    if (n < 0 || n > 11171) return null;
    return [Math.floor(n / 588), Math.floor((n % 588) / 28), n % 28];
  }
  function join(cho, jung, jong) { return String.fromCharCode(0xAC00 + cho * 588 + jung * 28 + (jong || 0)); }
  function pairOf(table, a, b) { return table[a + b] || null; }
  function unpair(table, c) {   // ㄺ → ["ㄹ","ㄱ"]
    for (var k in table) if (table[k] === c) return [k.charAt(0), k.charAt(1)];
    return null;
  }

  // 마지막 글자와 새 자모를 합칩니다. [지울 글자 수(0/1), 붙일 글자]
  function compose(last, j) {
    var s = split(last);
    if (isCho(j)) {
      if (s && s[2] === 0 && JONG.indexOf(j) > 0) return [1, join(s[0], s[1], JONG.indexOf(j))];
      if (s && s[2] > 0) {
        var p = pairOf(JONG_PAIR, JONG[s[2]], j);
        if (p) return [1, join(s[0], s[1], JONG.indexOf(p))];
      }
      return [0, j];
    }
    // 모음
    if (s && s[2] > 0) {                       // 받침을 다음 글자로 넘깁니다: 각+ㅏ → 가가
      var jong = JONG[s[2]], two = unpair(JONG_PAIR, jong);
      var keep = two ? JONG.indexOf(two[0]) : 0, move = two ? two[1] : jong;
      return [1, join(s[0], s[1], keep) + join(CHO.indexOf(move), JUNG.indexOf(j), 0)];
    }
    if (s && s[2] === 0) {
      var v = pairOf(JUNG_PAIR, JUNG.charAt(s[1]), j);
      if (v) return [1, join(s[0], JUNG.indexOf(v), 0)];
      return [0, j];
    }
    if (last && isCho(last)) return [1, join(CHO.indexOf(last), JUNG.indexOf(j), 0)];
    if (last && isJung(last)) {
      var w = pairOf(JUNG_PAIR, last, j);
      if (w) return [1, w];
    }
    return [0, j];
  }

  // 마지막 글자에서 자모 하나를 뺍니다. null 이면 통째로 지우는 원래 동작.
  function decompose(last) {
    var s = split(last);
    if (!s) {
      var u = unpair(JUNG_PAIR, last);
      return u ? u[0] : null;
    }
    if (s[2] > 0) {
      var two = unpair(JONG_PAIR, JONG[s[2]]);
      return join(s[0], s[1], two ? JONG.indexOf(two[0]) : 0);
    }
    var v = unpair(JUNG_PAIR, JUNG.charAt(s[1]));
    if (v) return join(s[0], JUNG.indexOf(v[0]), 0);
    return CHO.charAt(s[0]);
  }

  // ── 화면 자판 ──────────────────────────────────────────────────────────
  var KO = [
    "ㄱ", "ㄲ", "ㄴ", "ㄷ", "ㄸ", "ㄹ", "ㅁ", "ㅂ", "ㅃ", "ㅅ",
    "ㅆ", "ㅇ", "ㅈ", "ㅉ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ", " ",
    "ㅏ", "ㅐ", "ㅑ", "ㅒ", "ㅓ", "ㅔ", "ㅕ", "ㅖ", "ㅗ", "ㅘ",
    "ㅙ", "ㅚ", "ㅛ", "ㅜ", "ㅝ", "ㅞ", "ㅟ", "ㅠ", "ㅡ", "ㅢ",
    "ㅣ", "·", "-", "~", "!", "?", "♡", "♪", "★", "…",
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
    "A", "B", "C", "D", "E", "F", "G", "H", "I", "J",
    "K", "L", "M", "N", "O", "P", "Q", "R", "S", "T",
    "U", "V", "W", "X", "Y", "Z", " ", " ", "전환", "결정"
  ];

  var _table = Window_NameInput.prototype.table;
  Window_NameInput.prototype.table = function () {
    return [KO].concat(_table.call(this));
  };

  function editReplaceLast(edit, drop, text) {
    var name = edit._name;
    if (drop) name = name.slice(0, -1);
    if (name.length + text.length > edit._maxLength) return false;
    edit._name = name + text;
    edit._index = edit._name.length;
    edit.refresh();
    return true;
  }

  var _onNameAdd = Window_NameInput.prototype.onNameAdd;
  Window_NameInput.prototype.onNameAdd = function () {
    var c = this.character();
    if (!isJamo(c)) return _onNameAdd.call(this);
    var edit = this._editWindow;
    var r = compose(edit._name.slice(-1), c);
    if (editReplaceLast(edit, r[0], r[1])) SoundManager.playOk();
    else SoundManager.playBuzzer();
  };

  var _back = Window_NameEdit.prototype.back;
  Window_NameEdit.prototype.back = function () {
    var last = this._name.slice(-1);
    var less = last ? decompose(last) : null;
    if (less === null) return _back.call(this);
    this._name = this._name.slice(0, -1) + less;
    this._index = this._name.length;
    this.refresh();
    return true;
  };

  // 시험·진단용
  window.GamelocHangulName = { compose: compose, decompose: decompose };
})();
