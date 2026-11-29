# Metre IA -- NOUVELLE CIBLE (29/11) : PLAN ENTIER -> pieces (nom + contour), portes, fenetres, en JSON.
# Pourquoi : recherche du 29/11 (journal) -- tout le monde fait image -> plan vectoriel (Raster2Seq, FloorplanVLM) ; on apprend
# sur les corrections HUMAINES de CubiCasa5K (outil/cubicasa_vers_plans.py), plus sur les etiquettes de notre programme.
# Entree : un dossier contenant plans.jsonl + img/ (DONNEES, defaut : cherche sous /kaggle/input). Sortie : SORTIE/.
# Examen : N_EXA plans du decoupage « test » de CubiCasa (jamais vus). Note = F1 des pieces (IoU >= 0,5, un pour un).
#   MODELE=... PAS=300 N_EXA=40 SUIVI_PAS=100 SORTIE=/content/sortie_x python entrainer_plan_json.py
import json, math, os, random, re, sys, time

DONNEES = os.environ.get("DONNEES", "/kaggle/input")
SORTIE = os.environ.get("SORTIE", "/content/sortie")
MODELE = os.environ.get("MODELE", "unsloth/Qwen3-VL-2B-Instruct-unsloth-bnb-4bit")
PAS = int(os.environ.get("PAS", "300"))
LR = float(os.environ.get("LR", "1e-4"))
LONG = int(os.environ.get("LONG", "4096"))
N_EXA = int(os.environ.get("N_EXA", "40"))
LOT, ACCU = int(os.environ.get("LOT", "1")), int(os.environ.get("ACCU", "8"))
MAX_CIBLE = int(os.environ.get("MAX_CIBLE", "3800"))   # caracteres : au-dela la reponse serait coupee par LONG
os.makedirs(SORTIE, exist_ok=True)

PJ = [os.path.join(dp, f) for dp, _, fs in os.walk(DONNEES) for f in fs if f == "plans.jsonl"][0]
BASE = os.path.dirname(PJ)
plans = [json.loads(l) for l in open(PJ, encoding="utf-8") if l.strip()]
appr = [p for p in plans if p["split"] in ("train", "val") and len(p["cible"]) <= MAX_CIBLE]
exa = sorted([p for p in plans if p["split"] == "test"], key=lambda p: p["plan"])
random.Random(3407).shuffle(exa); exa = exa[:N_EXA]
print("plans : %d | entrainement %d (cible <= %d car.) | examen %d (decoupage test, jamais vus)" % (len(plans), len(appr), MAX_CIBLE, len(exa)), flush=True)

QUESTION = ("Voici un plan d'architecte (vue de dessus). Releve toutes les pieces (nom et contour), toutes les portes et "
            "toutes les fenetres. Reponds en JSON : {\"pieces\": [[nom, [[x,y], ...]], ...], \"portes\": [[x0,y0,x1,y1], ...], "
            "\"fenetres\": [[x0,y0,x1,y1], ...]}. Coordonnees en millimes du plus grand cote de l'image (0 a 1000), "
            "pieces de haut en bas puis de gauche a droite ; une porte ou une fenetre = sa largeur (trait d'un bout a l'autre).")


# ---------- notation (par le code, contre la correction humaine) ----------
from shapely.geometry import Polygon


def lire_json(t):
    """JSON de l'IA -> dict ou None ; tolere un texte autour et une fin coupee (on garde les pieces completes)."""
    t = t.strip(); i = t.find("{")
    if i < 0: return None
    t = t[i:]

    def fermer(s):   # ajoute les ] et } manquants (reponse coupee)
        pile, chaine = [], False
        for ch in s:
            if ch == '"': chaine = not chaine
            elif not chaine and ch in "[{": pile.append("]" if ch == "[" else "}")
            elif not chaine and ch in "]}" and pile: pile.pop()
        return s + "".join(reversed(pile))
    for fin in range(len(t), 0, -1):
        if t[fin - 1] not in "}]": continue
        try: return json.loads(fermer(t[:fin]))
        except Exception: pass
        if len(t) - fin > 4000: break
    m = re.findall(r"\[\"([^\"]+)\",\s*(\[\[[\d,\[\]\s]+\]\])\]", t)   # secours : les pieces completes
    if m:
        try: return {"pieces": [[n, json.loads(c)] for n, c in m], "portes": [], "fenetres": []}
        except Exception: return None
    return None


def poly(c):
    try:
        g = Polygon([(float(x), float(y)) for x, y in c])
        if not g.is_valid: g = g.buffer(0)
        return g if g.area > 0 else None
    except Exception: return None


def f1_pieces(vrai, ia, seuil=0.5):
    V = [poly(c) for _, c in vrai]; V = [g for g in V if g is not None]
    I = [poly(c) for _, c in ia if isinstance(c, list)]; I = [g for g in I if g is not None]
    paires = sorted(((V[a].intersection(I[b]).area / max(1e-9, V[a].union(I[b]).area), a, b)
                     for a in range(len(V)) for b in range(len(I)) if V[a].intersects(I[b])), reverse=True)
    pris_v, pris_i, ok, surf5 = set(), set(), 0, 0
    for iou, a, b in paires:
        if iou < seuil: break
        if a in pris_v or b in pris_i: continue
        pris_v.add(a); pris_i.add(b); ok += 1; surf5 += abs(I[b].area - V[a].area) <= 0.05 * V[a].area
    p = ok / len(I) if I else 0.0; r = ok / len(V) if V else 0.0
    return (2 * p * r / (p + r) if p + r else 0.0), ok, len(V), surf5


def f1_segments(vrai, ia, tol=20):
    def proche(s, t):
        d1 = max(math.dist(s[:2], t[:2]), math.dist(s[2:4], t[2:4])); d2 = max(math.dist(s[:2], t[2:4]), math.dist(s[2:4], t[:2]))
        return min(d1, d2) <= tol
    ia = [s for s in ia if isinstance(s, list) and len(s) >= 4]; pris = set(); ok = 0
    for s in vrai:
        for j, t in enumerate(ia):
            if j not in pris and proche(s, t): pris.add(j); ok += 1; break
    if not vrai and not ia: return 1.0
    p = ok / len(ia) if ia else 0.0; r = ok / len(vrai) if vrai else 0.0
    return 2 * p * r / (p + r) if p + r else 0.0


def noter(p, rep):
    v = json.loads(p["cible"]); d = lire_json(rep)
    if not d: return {"valide": 0, "f1": 0.0, "ok": 0, "n": len(v["pieces"]), "surf5": 0, "portes": 0.0, "fenetres": 0.0}
    f, ok, n, s5 = f1_pieces(v["pieces"], d.get("pieces") or [])
    return {"valide": 1, "f1": round(f, 3), "ok": ok, "n": n, "surf5": s5,
            "portes": round(f1_segments(v["portes"], d.get("portes") or []), 3), "fenetres": round(f1_segments(v["fenetres"], d.get("fenetres") or []), 3)}


if os.environ.get("A_SEC") == "1":   # essai sans GPU : la notation sur la correction elle-meme doit donner 1
    for p in exa[:5]: print(p["plan"], noter(p, p["cible"]), noter(p, p["cible"][:len(p["cible"]) // 2]))
    sys.exit(0)

# ---------- modele (methode du carnet unsloth, comme entrainer_qwen3vl.py) ----------
from unsloth import FastVisionModel
from PIL import Image
import torch
model, tok = FastVisionModel.from_pretrained(MODELE, load_in_4bit=True, use_gradient_checkpointing="unsloth")
model = FastVisionModel.get_peft_model(model, finetune_vision_layers=True, finetune_language_layers=True,
                                       finetune_attention_modules=True, finetune_mlp_modules=True,
                                       r=16, lora_alpha=16, lora_dropout=0, bias="none", random_state=3407)


def image(p): return Image.open(os.path.join(BASE, p["image"])).convert("RGB")


class Paresseux(list):
    """les images sont lues au moment voulu (4 000 plans de 1024 px ne tiennent pas en memoire).
    29/11 : une LISTE (TRL refuse un torch Dataset : « must be a Dataset or IterableDataset » ; une liste passe, comme avant)."""
    def __iter__(self):
        for i in range(len(self)): yield self[i]

    def __getitem__(self, i):
        if isinstance(i, slice): return [self[j] for j in range(*i.indices(len(self)))]
        p = list.__getitem__(self, i)
        return {"messages": [{"role": "user", "content": [{"type": "text", "text": QUESTION}, {"type": "image", "image": image(p)}]},
                             {"role": "assistant", "content": [{"type": "text", "text": p["cible"]}]}]}


def repondre(p, maxi=None):
    m = [{"role": "user", "content": [{"type": "text", "text": QUESTION}, {"type": "image"}]}]
    x = tok(image(p), tok.apply_chat_template(m, add_generation_prompt=True), add_special_tokens=False, return_tensors="pt").to("cuda")
    with torch.no_grad():
        out = model.generate(**x, max_new_tokens=maxi or min(4000, int(len(p["cible"]) * 1.6) + 300), do_sample=False, use_cache=True)
    return tok.decode(out[0][x["input_ids"].shape[1]:], skip_special_tokens=True)


random.Random(3407).shuffle(appr)
data = Paresseux(appr)
from unsloth.trainer import UnslothVisionDataCollator
from trl import SFTTrainer, SFTConfig
from transformers import TrainerCallback
SUIVI = int(os.environ.get("SUIVI_PAS", "0")); cbs = []
if SUIVI:   # suivi de la pensee PENDANT l'entrainement : 2 plans d'examen, reponse et note tous les SUIVI pas
    g_suivi = open(os.path.join(SORTIE, "suivi_pensee.jsonl"), "w", encoding="utf-8")

    def sonder(pas):
        try:
            FastVisionModel.for_inference(model)
            for p in exa[:2]:
                t0 = time.time(); rep = repondre(p); n = noter(p, rep)
                g_suivi.write(json.dumps({"pas": pas, "plan": p["plan"], "reponse": rep, "note": n}, ensure_ascii=False) + "\n"); g_suivi.flush()
                print("SUIVI pas %d | %s | %s | %.0f s | IA : %s" % (pas, p["plan"], n, time.time() - t0, rep[:200].replace("\n", " ")), flush=True)
        except Exception as ex:
            print("SUIVI ERREUR pas %d : %s" % (pas, str(ex)[:300]), flush=True)
        finally:
            FastVisionModel.for_training(model)

    class Suivi(TrainerCallback):
        def on_step_end(self, args, state, control, **kw):
            if state.global_step % SUIVI == 0: sonder(state.global_step)
    cbs = [Suivi()]
FastVisionModel.for_training(model)
tr = SFTTrainer(model=model, tokenizer=tok, callbacks=cbs, data_collator=UnslothVisionDataCollator(model, tok, resize="max"), train_dataset=data,
                args=SFTConfig(per_device_train_batch_size=LOT, gradient_accumulation_steps=ACCU, warmup_steps=10, max_steps=PAS,
                               learning_rate=LR, logging_steps=10, max_grad_norm=1.0, optim="adamw_8bit", weight_decay=0.01,
                               lr_scheduler_type="linear", seed=3407, output_dir=os.path.join(SORTIE, "points"), save_strategy="no",
                               report_to="none", remove_unused_columns=False, dataset_text_field="",
                               dataset_kwargs={"skip_prepare_dataset": True}, max_length=LONG, dataloader_num_workers=2))
t0 = time.time(); st = tr.train()
print("ENTRAINEMENT FINI | %.0f min | perte finale %.3f" % ((time.time() - t0) / 60, st.training_loss), flush=True)
json.dump(tr.state.log_history, open(os.path.join(SORTIE, "pertes.json"), "w"))
for h in tr.state.log_history:
    if "loss" in h: print("pas %s | perte %.3f | grad %s" % (h.get("step"), h["loss"], h.get("grad_norm")), flush=True)
model.save_pretrained(os.path.join(SORTIE, "lora")); tok.save_pretrained(os.path.join(SORTIE, "lora"))

# ---------- examen ----------
FastVisionModel.for_inference(model)
g = open(os.path.join(SORTIE, "examen_modele.jsonl"), "w", encoding="utf-8"); N = []
t0 = time.time()
for p in exa:
    rep = repondre(p); n = noter(p, rep); N.append(n)
    g.write(json.dumps({"plan": p["plan"], "image": p["image"], "reponse": rep, "note": n}, ensure_ascii=False) + "\n"); g.flush()
    print("EXAMEN %-28s %s" % (p["plan"], n), flush=True)
m = lambda k: round(sum(x[k] for x in N) / max(1, len(N)), 3)
bilan = {"plan_json": {"fiches": len(N), "justes": sum(x["f1"] >= 0.8 for x in N), "note_moyenne": m("f1")},
         "json_valide": m("valide"), "pieces_trouvees": "%d/%d" % (sum(x["ok"] for x in N), sum(x["n"] for x in N)),
         "surface_5pc": "%d/%d" % (sum(x["surf5"] for x in N), sum(x["n"] for x in N)),
         "portes_f1": m("portes"), "fenetres_f1": m("fenetres"), "minutes_examen": round((time.time() - t0) / 60)}
json.dump(bilan, open(os.path.join(SORTIE, "bilan_sujets.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("BILAN PAR SUJET :", json.dumps(bilan, ensure_ascii=False), flush=True)
