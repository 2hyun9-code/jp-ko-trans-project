# encoding: utf-8
#==============================================================================
# 한글 이름 입력 (자동번역기가 넣은 스크립트 · RPG Maker VX Ace)
#------------------------------------------------------------------------------
# 이름 입력 화면 자판 첫 쪽을 한글 자모로 바꾸고, 고르는 대로 글자를 조합합니다.
# 원래 자판(가나·영문)은 [전환] 으로 넘기면 그대로 있습니다. 지우기는 자모 하나씩.
# VX Ace 는 윈도우 한글 입력기를 받지 못해 화면 자판으로만 입력합니다.
# 게임 글꼴에 한글이 없으면 한글이 든 글자만 윈도우 한글 글꼴로 그립니다.
#==============================================================================

module GamelocHangul
  CHO  = %w(ㄱ ㄲ ㄴ ㄷ ㄸ ㄹ ㅁ ㅂ ㅃ ㅅ ㅆ ㅇ ㅈ ㅉ ㅊ ㅋ ㅌ ㅍ ㅎ)
  JUNG = %w(ㅏ ㅐ ㅑ ㅒ ㅓ ㅔ ㅕ ㅖ ㅗ ㅘ ㅙ ㅚ ㅛ ㅜ ㅝ ㅞ ㅟ ㅠ ㅡ ㅢ ㅣ)
  JONG = [""] + %w(ㄱ ㄲ ㄳ ㄴ ㄵ ㄶ ㄷ ㄹ ㄺ ㄻ ㄼ ㄽ ㄾ ㄿ ㅀ ㅁ ㅂ ㅄ ㅅ ㅆ ㅇ ㅈ ㅊ ㅋ ㅌ ㅍ ㅎ)
  JONG_PAIR = { "ㄱㅅ" => "ㄳ", "ㄴㅈ" => "ㄵ", "ㄴㅎ" => "ㄶ", "ㄹㄱ" => "ㄺ", "ㄹㅁ" => "ㄻ",
                "ㄹㅂ" => "ㄼ", "ㄹㅅ" => "ㄽ", "ㄹㅌ" => "ㄾ", "ㄹㅍ" => "ㄿ", "ㄹㅎ" => "ㅀ",
                "ㅂㅅ" => "ㅄ" }
  JUNG_PAIR = { "ㅗㅏ" => "ㅘ", "ㅗㅐ" => "ㅙ", "ㅗㅣ" => "ㅚ", "ㅜㅓ" => "ㅝ", "ㅜㅔ" => "ㅞ",
                "ㅜㅣ" => "ㅟ", "ㅡㅣ" => "ㅢ" }

  KEYS = [
    "ㄱ","ㄲ","ㄴ","ㄷ","ㄸ","ㄹ","ㅁ","ㅂ","ㅃ","ㅅ",
    "ㅆ","ㅇ","ㅈ","ㅉ","ㅊ","ㅋ","ㅌ","ㅍ","ㅎ"," ",
    "ㅏ","ㅐ","ㅑ","ㅒ","ㅓ","ㅔ","ㅕ","ㅖ","ㅗ","ㅘ",
    "ㅙ","ㅚ","ㅛ","ㅜ","ㅝ","ㅞ","ㅟ","ㅠ","ㅡ","ㅢ",
    "ㅣ","·","-","~","!","?","♡","♪","★","…",
    "0","1","2","3","4","5","6","7","8","9",
    "A","B","C","D","E","F","G","H","I","J",
    "K","L","M","N","O","P","Q","R","S","T",
    "U","V","W","X","Y","Z"," "," ","전환","결정"
  ]

  def self.cho?(c);  CHO.include?(c);  end
  def self.jung?(c); JUNG.include?(c); end
  def self.jamo?(c); c.is_a?(String) && (cho?(c) || jung?(c)); end

  def self.split(c)
    return nil if c.nil? || c.empty?
    n = c.ord - 0xAC00
    return nil if n < 0 || n > 11171
    [n / 588, (n % 588) / 28, n % 28]
  end

  def self.join(cho, jung, jong = 0)
    [0xAC00 + cho * 588 + jung * 28 + jong].pack("U")
  end

  def self.unpair(table, c)
    table.each { |k, v| return [k[0], k[1]] if v == c }
    nil
  end

  # [지울 글자 수, 붙일 글자]
  def self.compose(last, j)
    s = split(last)
    if cho?(j)
      return [1, join(s[0], s[1], JONG.index(j))] if s && s[2] == 0 && JONG.index(j).to_i > 0
      if s && s[2] > 0
        p = JONG_PAIR[JONG[s[2]] + j]
        return [1, join(s[0], s[1], JONG.index(p))] if p
      end
      return [0, j]
    end
    if s && s[2] > 0
      jong = JONG[s[2]]
      two = unpair(JONG_PAIR, jong)
      keep = two ? JONG.index(two[0]) : 0
      move = two ? two[1] : jong
      return [1, join(s[0], s[1], keep) + join(CHO.index(move), JUNG.index(j), 0)]
    end
    if s
      v = JUNG_PAIR[JUNG[s[1]] + j]
      return v ? [1, join(s[0], JUNG.index(v), 0)] : [0, j]
    end
    return [1, join(CHO.index(last), JUNG.index(j), 0)] if last && cho?(last)
    if last && jung?(last)
      w = JUNG_PAIR[last + j]
      return [1, w] if w
    end
    [0, j]
  end

  # 마지막 글자에서 자모 하나를 뺀 것. nil 이면 원래대로 통째로 지움.
  def self.decompose(last)
    s = split(last)
    unless s
      u = unpair(JUNG_PAIR, last)
      return u ? u[0] : nil
    end
    if s[2] > 0
      two = unpair(JONG_PAIR, JONG[s[2]])
      return join(s[0], s[1], two ? JONG.index(two[0]) : 0)
    end
    v = unpair(JUNG_PAIR, JUNG[s[1]])
    return join(s[0], JUNG.index(v[0]), 0) if v
    CHO[s[0]]
  end

  # ── 한글 글꼴 ──────────────────────────────────────────────────────────
  KO_FONTS = ["Malgun Gothic", "맑은 고딕", "Gulim", "굴림", "Dotum", "돋움", "Batang", "바탕"]
  KO_CAPABLE = /malgun|맑은|gulim|굴림|dotum|돋움|batang|바탕|gungsuh|궁서|nanum|나눔|noto sans kr|noto sans cjk|source han|본고딕|kopub|spoqa|pretendard|un ?batang|un ?dotum|d2coding|hy|함초롬|hcr/i
  HANGUL = /[ᄀ-ᇿ㄰-㆏가-힣]/

  def self.ko_fonts
    @ko_fonts ||= KO_FONTS.select { |f| Font.exist?(f) rescue false }
  end

  def self.font_ok?(name)
    @font_ok ||= {}
    return @font_ok[name] if @font_ok.key?(name)
    @font_ok[name] = (Font.exist?(name) rescue false)
  end

  def self.needs_swap?(font, text)
    return false if text.nil? || ko_fonts.empty?
    return false unless text.to_s =~ HANGUL
    names = Array(font.name)
    first = names.find { |n| font_ok?(n) } || names[0].to_s
    first.to_s !~ KO_CAPABLE
  end
end

class Bitmap
  alias gameloc_hangul_draw_text draw_text
  def draw_text(*args)
    text = args[0].is_a?(Rect) ? args[1] : args[4]
    return gameloc_hangul_draw_text(*args) unless GamelocHangul.needs_swap?(font, text)
    old = font.name
    begin
      font.name = GamelocHangul.ko_fonts + Array(old)
      gameloc_hangul_draw_text(*args)
    ensure
      font.name = old
    end
  end

  alias gameloc_hangul_text_size text_size
  def text_size(str)
    return gameloc_hangul_text_size(str) unless GamelocHangul.needs_swap?(font, str)
    old = font.name
    begin
      font.name = GamelocHangul.ko_fonts + Array(old)
      gameloc_hangul_text_size(str)
    ensure
      font.name = old
    end
  end
end

class Window_NameInput
  alias gameloc_hangul_table table
  def table
    [GamelocHangul::KEYS] + gameloc_hangul_table
  end

  alias gameloc_hangul_on_name_add on_name_add
  def on_name_add
    c = character
    return gameloc_hangul_on_name_add unless GamelocHangul.jamo?(c)
    if @edit_window.gameloc_hangul_put(c)
      Sound.play_ok
    else
      Sound.play_buzzer
    end
  end
end

class Window_NameEdit
  def gameloc_hangul_put(c)
    drop, text = GamelocHangul.compose(@name[-1], c)
    base = drop > 0 ? @name[0...-1] : @name
    return false if base.size + text.size > @max_char
    @name = base + text
    @index = @name.size
    refresh
    true
  end

  alias gameloc_hangul_back back
  def back
    last = @name[-1]
    less = last ? GamelocHangul.decompose(last) : nil
    return gameloc_hangul_back if less.nil?
    @name = @name[0...-1] + less
    @index = @name.size
    refresh
    true
  end
end
