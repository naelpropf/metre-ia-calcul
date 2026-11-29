# Metre IA -- TEST DU MODELE SPECIALISE Raster2Seq TEL QUEL (29/11, declaration de 12 h 05 au journal).
# Raster2Seq (Cornell, SIGGRAPH 2026) : code MIT, poids CubiCasa CC BY-NC -> TEST seulement, jamais dans le service vendu.
# 1) les MEMES 40 plans d'examen CubiCasa que notre IA (entrainer_plan_json.py), meme notation -> bilan_sujets.json ;
# 2) les tuiles de plans FRANCAIS (jeu prive metre-ia-tuiles-fr) -> dessins des contours predits, juges a l'oeil.
# A lancer depuis le carnet Kaggle, une fois Raster2Seq installe dans R2S (voir faire_carnets.py, carnet kaggle_raster2seq).
import glob, json, math, os, random, re, shutil, subprocess, sys, time

R2S = os.environ.get("R2S", "/content/r2s")
ENTREE = os.environ.get("DONNEES", "/kaggle/input")
SORTIE = os.environ.get("SORTIE", "/kaggle/working")
ICI = os.path.dirname(os.path.abspath(__file__))

# --- 1) choisir les 40 plans d'examen EXACTEMENT comme entrainer_plan_json.py ---
PJ = [os.path.join(dp, f) for dp, _, fs in os.walk(ENTREE) for f in fs if f == "plans.jsonl"][0]
BASE = os.path.dirname(PJ)
plans = [json.loads(l) for l in open(PJ, encoding="utf-8") if l.strip()]
exa = sorted([p for p in plans if p["split"] == "test"], key=lambda p: p["plan"])
random.Random(3407).shuffle(exa); exa = exa[:40]
IN_CC, IN_FR = "/content/in_cc", "/content/in_fr"
for d in (IN_CC, IN_FR): shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
for p in exa: shutil.copy(os.path.join(BASE, p["image"]), os.path.join(IN_CC, p["plan"] + ".jpg"))
TJ = [os.path.join(dp, f) for dp, _, fs in os.walk(ENTREE) for f in fs if f == "tuiles.json"]
tuiles = json.load(open(TJ[0], encoding="utf-8")) if TJ else []
for t in tuiles: shutil.copy(os.path.join(os.path.dirname(TJ[0]), "img", t["tuile"]), os.path.join(IN_FR, t["tuile"]))
print("examen CubiCasa : %d plans | tuiles francaises : %d" % (len(exa), len(tuiles)), flush=True)

# --- 2) lancer Raster2Seq (commande officielle tools/predict_cc5k.sh, dossier d'images ordinaires) ---
ARGS = ["--dataset_name=cubicasa", "--checkpoint=hf:cubicasa5k", "--semantic_classes=12", "--input_channels", "3", "--poly2seq",
        "--seq_len", "512", "--num_bins", "32", "--disable_poly_refine", "--dec_attn_concat_src", "--per_token_sem_loss",
        "--use_anchor", "--ema4eval", "--save_pred", "--batch_size", "4"]
for nom, dossier in (("cc", IN_CC), ("fr", IN_FR)):
    t0 = time.time()
    r = subprocess.run([sys.executable, "predict.py", "--dataset_root=" + dossier, "--output_dir=/content/pred_" + nom] + ARGS,
                       cwd=R2S, capture_output=True, text=True)
    print("[%s] predict.py code %d en %.0f s" % (nom, r.returncode, time.time() - t0), flush=True)
    print("\n".join((r.stdout + r.stderr).splitlines()[-25:]), flush=True)

# --- 3) noter l'examen CubiCasa avec NOTRE notation (copiee de entrainer_plan_json.py) ---
src = open(os.path.join(ICI, "entrainer_plan_json.py"), encoding="utf-8").read()
ns = {"re": re, "json": json, "math": math}
exec(src[src.index("# ---------- notation"):src.index('if os.environ.get("A_SEC")')], ns)
PIECE_EXCLUES = {0, 9, 10}   # Outdoor, Window, Door (nos verites n'ont ni exterieur ni ouvertures dans « pieces »)
N = []; os.makedirs(os.path.join(SORTIE, "sortie_raster2seq_cc"), exist_ok=True)
g = open(os.path.join(SORTIE, "sortie_raster2seq_cc", "examen_modele.jsonl"), "w", encoding="utf-8")
for p in exa:
    js = glob.glob("/content/pred_cc/**/jsons/%s.json" % p["plan"], recursive=True)
    W, H = p["W"], p["H"]; s = 256 / max(W, H); nw, nh = int(W * s), int(H * s); left, top = (256 - nw) // 2, (256 - nh) // 2
    pieces = []
    if js:
        for o in json.load(open(js[0])):
            if o["category_id"] in PIECE_EXCLUES: continue
            pts = o["segmentation"]
            pts = pts if pts and isinstance(pts[0], list) else [pts[i:i + 2] for i in range(0, len(pts), 2)]
            pieces.append(["c%d" % o["category_id"], [[round(((x - left) / s) * 1000 / max(W, H)), round(((y - top) / s) * 1000 / max(W, H))] for x, y in pts]])
    rep = json.dumps({"pieces": pieces, "portes": [], "fenetres": []})
    n = ns["noter"](p, rep); N.append(n)
    g.write(json.dumps({"plan": p["plan"], "reponse": rep, "note": n, "json_trouve": bool(js)}) + "\n")
    print("EXAMEN %-36s %s" % (p["plan"], n), flush=True)
m = lambda k: round(sum(x[k] for x in N) / max(1, len(N)), 3)
bilan = {"plan_json": {"fiches": len(N), "justes": sum(x["f1"] >= 0.8 for x in N), "note_moyenne": m("f1")},
         "pieces_trouvees": "%d/%d" % (sum(x["ok"] for x in N), sum(x["n"] for x in N)),
         "surface_5pc": "%d/%d" % (sum(x["surf5"] for x in N), sum(x["n"] for x in N))}
json.dump(bilan, open(os.path.join(SORTIE, "sortie_raster2seq_cc", "bilan_sujets.json"), "w"), indent=1)
print("[raster2seq_cc] BILAN PAR SUJET :", json.dumps(bilan), flush=True)

# --- 4) garder les dessins (francais : tous ; CubiCasa : 6) pour le jugement a l'oeil ---
os.makedirs(os.path.join(SORTIE, "dessins_fr"), exist_ok=True); os.makedirs(os.path.join(SORTIE, "dessins_cc"), exist_ok=True)
for f in glob.glob("/content/pred_fr/**/*.png", recursive=True): shutil.copy(f, os.path.join(SORTIE, "dessins_fr", os.path.basename(f)))
for f in sorted(glob.glob("/content/pred_cc/**/*_pred_floorplan.png", recursive=True))[:6]: shutil.copy(f, os.path.join(SORTIE, "dessins_cc", os.path.basename(f)))
for f in glob.glob("/content/pred_fr/**/jsons/*.json", recursive=True): shutil.copy(f, os.path.join(SORTIE, "dessins_fr", os.path.basename(f)))
print("dessins gardes :", len(os.listdir(os.path.join(SORTIE, "dessins_fr"))), "francais", flush=True)
