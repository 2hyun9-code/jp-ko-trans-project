// 자동번역기 · Unity 모자이크 제거 플러그인 (BepInEx 5 Mono / BepInEx 6 IL2CPP 공용 소스)
//
// 원리: 게임이 모자이크를 '따로 덮는 물체' 로 그릴 때(이름·재질·셰이더·텍스처에 mosaic,
// モザイク 같은 말이 들어감) 그 물체의 그리기만 끕니다. 그림에 모자이크가 미리 그려져
// 있으면 밑에 원본이 없으므로 없앨 수 없습니다.
//
// 설정: BepInEx\config\gameloc_demosaic.txt (번역기 치트 창이 고칩니다. 2초마다 다시 읽음)
//   enabled=1 / key=F8 / 찾을 단어 한 줄에 하나 / '-단어' 는 제외
// 게임 안에서 F8(설정 가능)로 켜고 끕니다. 끄면 숨긴 것을 모두 되돌립니다.
//
// 빌드: build_demosaic.ps1 (IL2CPP 는 -define:IL2CPP)

using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.CompilerServices;
using System.Text;
using BepInEx;
using BepInEx.Logging;
using UnityEngine;
#if IL2CPP
using BepInEx.Unity.IL2CPP;
using Il2CppInterop.Runtime;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
#endif

namespace Gameloc.Demosaic
{
#if IL2CPP
    [BepInPlugin(Core.Guid, Core.PluginName, Core.Version)]
    public class Plugin : BasePlugin
    {
        public override void Load()
        {
            Core.Log = Log;
            try
            {
                AddComponent<Runner>();
                Core.Started();
            }
            catch (Exception e)
            {
                Log.LogError("모자이크 제거를 시작하지 못했습니다: " + e);
            }
        }
    }

    public class Runner : MonoBehaviour
    {
        public Runner(IntPtr ptr) : base(ptr) { }
        public void Update() { Core.Tick(); }
    }
#else
    [BepInPlugin(Core.Guid, Core.PluginName, Core.Version)]
    public class Plugin : BaseUnityPlugin
    {
        void Awake()
        {
            Core.Log = Logger;
            try
            {
                // BepInEx 관리 오브젝트를 지우는 게임이 있어 따로 만든 오브젝트에서 돌립니다.
                var go = new GameObject("GamelocDemosaic");
                DontDestroyOnLoad(go);
                go.hideFlags = HideFlags.HideAndDontSave;
                go.AddComponent<Runner>();
                Core.Started();
            }
            catch (Exception e)
            {
                Logger.LogError("모자이크 제거를 시작하지 못했습니다: " + e);
            }
        }
    }

    public class Runner : MonoBehaviour
    {
        void Update() { Core.Tick(); }
    }
#endif

    internal static class Core
    {
        public const string Guid = "gameloc.demosaic";
        public const string PluginName = "Gameloc Demosaic";
        public const string Version = "1.0.0";

        public static ManualLogSource Log;

        static readonly string[] DefaultKeys =
            { "mosaic", "mozaic", "mozaiku", "mosaik", "モザイク", "censor", "pixelate", "pixelation", "pixelize" };

        static string cfgPath;
        static DateTime cfgTime = DateTime.MinValue;
        static float nextCfg, nextScan;
        static bool on = true;
        static bool cfgOn = true, cfgLoaded;
        static KeyCode key = KeyCode.F8;
        static bool keyBroken, uiBroken;
        static string[] keys = DefaultKeys;
        static string[] excludes = new string[0];

        static readonly List<Renderer> hidRen = new List<Renderer>();
        static readonly List<Behaviour> hidBeh = new List<Behaviour>();
        static readonly HashSet<int> hidIds = new HashSet<int>();
        static readonly HashSet<string> notes = new HashSet<string>();
        static int logged;

        public static void Started()
        {
            try { cfgPath = Path.Combine(Paths.ConfigPath, "gameloc_demosaic.txt"); }
            catch { cfgPath = null; }
            LoadConfig();
            Log.LogInfo("모자이크 제거 " + Version + " 시작 · " + (on ? "켜짐" : "꺼짐")
                        + " · 단어 " + keys.Length + "개 · 켜기/끄기 키 " + key);
        }

        // ── 설정 ──────────────────────────────────────────────────────────────
        static void WriteDefaultConfig()
        {
            var sb = new StringBuilder();
            sb.AppendLine("# 자동번역기 모자이크 제거 설정 (번역기 치트 창에서 바꿀 수 있습니다)");
            sb.AppendLine("# enabled=1 이면 켜짐, 0 이면 꺼짐. 게임 안에서는 key 로 켜고 끕니다.");
            sb.AppendLine("enabled=1");
            sb.AppendLine("key=F8");
            sb.AppendLine("# 이름·재질·셰이더·텍스처에 이 말이 들어가면 숨깁니다 (한 줄에 하나).");
            sb.AppendLine("# 앞에 - 를 붙이면 그 말이 들어간 것은 건드리지 않습니다 (예: -sensor).");
            foreach (var k in DefaultKeys) sb.AppendLine(k);
            File.WriteAllText(cfgPath, sb.ToString(), new UTF8Encoding(false));
        }

        static void LoadConfig()
        {
            if (cfgPath == null) return;
            try
            {
                if (!File.Exists(cfgPath)) WriteDefaultConfig();
                var t = File.GetLastWriteTimeUtc(cfgPath);
                if (t == cfgTime) return;
                cfgTime = t;
                var ks = new List<string>();
                var ex = new List<string>();
                bool en = true;
                foreach (var raw in File.ReadAllLines(cfgPath, Encoding.UTF8))
                {
                    var line = raw.Trim();
                    if (line.Length == 0 || line.StartsWith("#")) continue;
                    int eq = line.IndexOf('=');
                    if (eq > 0)
                    {
                        var name = line.Substring(0, eq).Trim().ToLowerInvariant();
                        var val = line.Substring(eq + 1).Trim();
                        if (name == "enabled") { en = val != "0" && val.ToLowerInvariant() != "false"; continue; }
                        if (name == "key")
                        {
                            try { key = (KeyCode)Enum.Parse(typeof(KeyCode), val, true); }
                            catch { Log.LogWarning("알 수 없는 키: " + val + " (F8 을 씁니다)"); key = KeyCode.F8; }
                            continue;
                        }
                    }
                    if (line.StartsWith("-")) { if (line.Length > 1) ex.Add(line.Substring(1).Trim().ToLowerInvariant()); }
                    else ks.Add(line.ToLowerInvariant());
                }
                keys = ks.ToArray();
                excludes = ex.ToArray();
                if (!cfgLoaded) { cfgLoaded = true; cfgOn = on = en; }
                else if (en != cfgOn) { cfgOn = en; SetOn(en, "설정 파일"); }
            }
            catch (Exception e)
            {
                Log.LogWarning("설정 파일을 읽지 못했습니다: " + e.Message);
            }
        }

        static void SetOn(bool value, string why)
        {
            if (value == on) return;
            on = value;
            if (!on) Restore();
            else nextScan = 0;
            Log.LogInfo("모자이크 제거 " + (on ? "켜짐" : "꺼짐") + " (" + why + ")");
        }

        // ── 매 프레임 ────────────────────────────────────────────────────────
        public static void Tick()
        {
            float now;
            try { now = Time.realtimeSinceStartup; } catch { return; }
            if (now >= nextCfg) { nextCfg = now + 2f; LoadConfig(); }
            if (!keyBroken)
            {
                try { if (KeyPressed()) SetOn(!on, key + " 키"); }
                catch (Exception e)
                {
                    keyBroken = true;
                    Log.LogWarning("이 게임에서는 단축키를 읽을 수 없습니다(설정 파일로만 켜고 끕니다): " + e.Message);
                }
            }
            if (!on) return;
            Enforce();
            if (now >= nextScan)
            {
                nextScan = now + 0.5f;
                try { Scan(); }
                catch (Exception e) { Note("scan", "검사 중 오류: " + e.Message); }
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static bool KeyPressed() { return Input.GetKeyDown(key); }

        // ── 찾기 ──────────────────────────────────────────────────────────────
#if IL2CPP
        static List<T> Find<T>() where T : UnityEngine.Object
        {
            var list = new List<T>();
            Il2CppReferenceArray<UnityEngine.Object> arr = null;
            var t = Il2CppType.Of<T>();
            try { arr = UnityEngine.Object.FindObjectsOfType(t); } catch { }
            if (arr == null)
            {
                try { arr = Resources.FindObjectsOfTypeAll(t); } catch { }
            }
            if (arr == null) return list;
            for (int i = 0; i < arr.Length; i++)
            {
                var o = arr[i];
                if (o == null) continue;
                var c = o.TryCast<T>();
                if (c != null) list.Add(c);
            }
            return list;
        }

        static T As<T>(UnityEngine.Object o) where T : UnityEngine.Object
        {
            return o == null ? null : o.TryCast<T>();
        }

        static string TypeName(Component c)
        {
            try { return c.GetIl2CppType().Name; } catch { return ""; }
        }
#else
        static List<T> Find<T>() where T : UnityEngine.Object
        {
            var list = new List<T>();
            UnityEngine.Object[] arr = null;
            try { arr = UnityEngine.Object.FindObjectsOfType(typeof(T)); } catch { }
            if (arr == null)
            {
                try { arr = Resources.FindObjectsOfTypeAll(typeof(T)); } catch { }
            }
            if (arr == null) return list;
            foreach (var o in arr)
            {
                var c = o as T;
                if (c != null) list.Add(c);
            }
            return list;
        }

        static T As<T>(UnityEngine.Object o) where T : UnityEngine.Object
        {
            return o as T;
        }

        static string TypeName(Component c)
        {
            return c.GetType().Name;
        }
#endif

        // ── 판정 ──────────────────────────────────────────────────────────────
        static string Hit(string s)
        {
            if (string.IsNullOrEmpty(s)) return null;
            var l = s.ToLowerInvariant();
            foreach (var k in keys) if (k.Length > 0 && l.Contains(k)) return k;
            return null;
        }

        static bool Excluded(string s)
        {
            if (string.IsNullOrEmpty(s) || excludes.Length == 0) return false;
            var l = s.ToLowerInvariant();
            foreach (var k in excludes) if (k.Length > 0 && l.Contains(k)) return true;
            return false;
        }

        static string SafeName(UnityEngine.Object o)
        {
            try { return o == null ? null : o.name; } catch { return null; }
        }

        // 재질 하나를 설명하는 이름들(재질 · 셰이더 · 텍스처)
        static void MatNames(Material m, List<string> into)
        {
            if (m == null) return;
            into.Add(SafeName(m));
            try { into.Add(SafeName(m.shader)); } catch { }
            try { if (m.HasProperty("_MainTex")) into.Add(SafeName(m.mainTexture)); } catch { }
        }

        static string HitAny(List<string> names)
        {
            foreach (var n in names) { var k = Hit(n); if (k != null) return n; }
            return null;
        }

        static bool ExcludedAny(List<string> names)
        {
            foreach (var n in names) if (Excluded(n)) return true;
            return false;
        }

        static string Reason(Component c, List<string> ownNames)
        {
            var go = c.gameObject;
            string goName = SafeName(go);
            string parent = null;
            try { var p = go.transform.parent; if (p != null) parent = SafeName(p); } catch { }
            if (Excluded(goName) || Excluded(parent) || ExcludedAny(ownNames)) return null;
            if (Hit(goName) != null) return "오브젝트 '" + goName + "'";
            if (Hit(parent) != null) return "부모 '" + parent + "' 아래 '" + goName + "'";
            return null;
        }

        static string RendererReason(Renderer r)
        {
            var own = new List<string>();
            var sr = As<SpriteRenderer>(r);
            if (sr != null) { try { own.Add(SafeName(sr.sprite)); } catch { } }
            int total = 0, matched = 0;
            string first = null;
            try
            {
                var mats = r.sharedMaterials;
                for (int i = 0; i < mats.Length; i++)
                {
                    var m = mats[i];
                    if (m == null) continue;
                    var names = new List<string>();
                    MatNames(m, names);
                    own.AddRange(names);
                    total++;
                    var h = HitAny(names);
                    if (h != null) { matched++; if (first == null) first = h; }
                }
            }
            catch { }
            var why = Reason(r, own);
            if (why != null) return why;
            if (ExcludedAny(own)) return null;
            if (sr != null && own.Count > 0 && Hit(own[0]) != null) return "스프라이트 '" + own[0] + "'";
            if (total > 0 && matched == total) return "재질 '" + first + "' (" + SafeName(r.gameObject) + ")";
            if (matched > 0)
                Note("part:" + SafeName(r.gameObject),
                     "'" + SafeName(r.gameObject) + "' 는 재질 일부('" + first + "')만 모자이크라 그대로 둡니다 "
                     + "(통째로 숨기면 다른 부분도 사라집니다).");
            return null;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        static string GraphicReason(Behaviour b)
        {
            var g = As<UnityEngine.UI.Graphic>(b);
            if (g == null) return null;
            var own = new List<string>();
            try { MatNames(g.material, own); } catch { }
            try { own.Add(SafeName(g.mainTexture)); } catch { }
            var why = Reason(g, own);
            if (why != null) return why;
            if (ExcludedAny(own)) return null;
            var h = HitAny(own);
            return h == null ? null : "UI 그림 '" + h + "' (" + SafeName(g.gameObject) + ")";
        }

        static string CameraReason(Behaviour b)
        {
            Camera cam = As<Camera>(b);
            bool onCamera = cam != null;
            if (!onCamera)
            {
                try { onCamera = b.GetComponent<Camera>() != null; } catch { }
            }
            if (!onCamera) return null;
            string goName = SafeName(b.gameObject);
            if (Excluded(goName)) return null;
            if (cam != null)
                return Hit(goName) != null ? "카메라 '" + goName + "'" : null;
            string tn = TypeName(b);
            if (Excluded(tn)) return null;
            return Hit(tn) != null ? "화면 효과 '" + tn + "' (" + goName + ")" : null;
        }

        // ── 숨기기 · 되돌리기 ─────────────────────────────────────────────────
        static void Scan()
        {
            if (keys.Length == 0) return;
            int found = 0;
            foreach (var r in Find<Renderer>())
            {
                int id;
                try { if (!r.enabled) continue; id = r.GetInstanceID(); } catch { continue; }
                if (hidIds.Contains(id)) continue;
                var why = RendererReason(r);
                if (why == null) continue;
                try { r.enabled = false; } catch { continue; }
                hidIds.Add(id);
                hidRen.Add(r);
                found++;
                Hid(why);
            }
            foreach (var b in Find<Behaviour>())
            {
                int id;
                try { if (!b.enabled) continue; id = b.GetInstanceID(); } catch { continue; }
                if (hidIds.Contains(id)) continue;
                string why = null;
                if (!uiBroken)
                {
                    try { why = GraphicReason(b); }
                    catch (Exception e)
                    {
                        uiBroken = true;
                        Log.LogInfo("UI 그림 검사는 이 게임에서 쓸 수 없어 건너뜁니다: " + e.GetType().Name);
                    }
                }
                if (why == null) why = CameraReason(b);
                if (why == null) continue;
                try { b.enabled = false; } catch { continue; }
                hidIds.Add(id);
                hidBeh.Add(b);
                found++;
                Hid(why);
            }
            if (found > 0) Log.LogInfo("모자이크로 보이는 것 " + found + "개를 숨겼습니다 (지금까지 " + hidIds.Count + "개).");
        }

        static void Hid(string why)
        {
            if (logged < 300) Log.LogInfo("  숨김: " + why);
            logged++;
        }

        // 게임이 다시 켜면 다시 끕니다. 사라진 것은 목록에서 뺍니다.
        static void Enforce()
        {
            for (int i = hidRen.Count - 1; i >= 0; i--)
            {
                var r = hidRen[i];
                try
                {
                    if (r == null) { hidRen.RemoveAt(i); continue; }
                    if (r.enabled) r.enabled = false;
                }
                catch { hidRen.RemoveAt(i); }
            }
            for (int i = hidBeh.Count - 1; i >= 0; i--)
            {
                var b = hidBeh[i];
                try
                {
                    if (b == null) { hidBeh.RemoveAt(i); continue; }
                    if (b.enabled) b.enabled = false;
                }
                catch { hidBeh.RemoveAt(i); }
            }
        }

        static void Restore()
        {
            int n = 0;
            foreach (var r in hidRen) { try { if (r != null) { r.enabled = true; n++; } } catch { } }
            foreach (var b in hidBeh) { try { if (b != null) { b.enabled = true; n++; } } catch { } }
            hidRen.Clear();
            hidBeh.Clear();
            hidIds.Clear();
            if (n > 0) Log.LogInfo("숨겼던 " + n + "개를 되돌렸습니다.");
        }

        static void Note(string id, string msg)
        {
            if (notes.Count < 200 && notes.Add(id)) Log.LogInfo(msg);
        }
    }
}
