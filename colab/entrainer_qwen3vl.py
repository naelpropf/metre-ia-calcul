# Metre IA -- ETAPE 1 de l'apprentissage : Qwen3-VL-2B (apache-2.0) apprend « PLAN puis REPONSE » sur nos fiches v2.
# Methode : carnet officiel unsloth « Qwen3_VL_(8B)-Vision » (Colab T4 gratuit), seul le modele change (2B, 4 bits) + LoRA r=16.
# Entree : fiches.zip (exercices.jsonl + img/) envoye dans /content.  Sortie : /content/sortie/ (adaptateur LoRA + reponses
# du modele sur les fiches d'EXAMEN, au meme format que les fiches -> pensee_dessinee.py les dessine au PC).
# EXAMEN : un dossier entier jamais vu a l'entrainement (DOSSIER_EXAMEN, sinon le dernier par ordre alphabetique).
# Note : on mesure si le contour rendu tombe a 1 % / 3 % de la surface ecrite (echelle tiree de la fiche juste).
#   Colab :  !pip install -q unsloth   puis   !python entrainer_qwen3vl.py
import json, math, os, random, re, sys, time, zipfile

ENTREE = os.environ.get("ENTREE", "/content")
SORTIE = os.environ.get("SORTIE", "/content/sortie")
MODELE = os.environ.get("MODELE", "unsloth/Qwen3-VL-2B-Instruct-unsloth-bnb-4bit")
PAS = int(os.environ.get("PAS", "300"))
LR = float(os.environ.get("LR", "1e-4"))   # 28/11 : 2e-4 -> grad_norm nan au pas 30 (essai) ; plus doux
LONG = int(os.environ.get("LONG", "3072"))   # 28/11 : 2048 risquait de couper la REPONSE (contour) des longues fiches
N_EXA = int(os.environ.get("N_EXA", "16"))
EXAMEN_SEUL = os.environ.get("EXAMEN_SEUL")
SEC = os.environ.get("A_SEC") == "1"   # test sans GPU : lit les fiches, fait le decoupage, n'entraine pas
os.makedirs(SORTIE, exist_ok=True)

# 1) fiches
z = os.path.join(ENTREE, "fiches.zip")
if os.path.exists(z) and not os.path.exists(os.path.join(ENTREE, "fiches")):
    zipfile.ZipFile(z).extractall(os.path.join(ENTREE, "fiches"))
racine = os.path.join(ENTREE, "fiches") if os.path.exists(os.path.join(ENTREE, "fiches")) else ENTREE
FJ = [os.path.join(dp, f) for dp, _, fs in os.walk(racine) for f in fs if f == "exercices.jsonl"][0]
BASE = os.path.dirname(FJ)
fiches = [json.loads(l) for l in open(FJ, encoding="utf-8") if l.strip()]
fiches = [f for f in fiches if f.get("v") == 2]
# 28/11 soir : CONTROLE DES FICHES (kaggle/controle_fiches.py -> colab/fiches_ecartees.json) : on retire de la pensee les traits
# qui ne tombent sur aucun dessin, et on ecarte les dossiers non fiables (jamais l'examen). CONTROLE=0 pour s'en passer.
_ce = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fiches_ecartees.json")
if os.path.exists(_ce) and os.environ.get("CONTROLE", "1") == "1":
    _c = json.load(open(_ce, encoding="utf-8")); _n0 = len(fiches); _nt = 0
    fiches = [f for f in fiches if f["image"].split("/")[-1].split("_")[0] not in set(_c["dossiers"]) or f["image"].split("/")[-1].startswith(os.environ.get("DOSSIER_EXAMEN", "#"))]
    for f in fiches:
        if f["image"].split("/")[-1].startswith(os.environ.get("DOSSIER_EXAMEN", "#") + "_"): continue   # l'examen n'est jamais touche
        mauvais = _c["traits"].get(f["image"].split("/")[-1])
        if mauvais and f.get("pensee"):
            for cle in ("murs", "exclus", "cotes"):
                avant = len(f["pensee"].get(cle, [])); f["pensee"][cle] = [t for t in f["pensee"].get(cle, []) if t[:4] not in mauvais]; _nt += avant - len(f["pensee"][cle])
    print("CONTROLE : %d fiches ecartees (dossiers %s), %d traits retires" % (_n0 - len(fiches), _c["dossiers"], _nt), flush=True)
# 28/11 soir : BANQUE = dossier d'une banque de plans convertie (ex. CubiCasa5k, outil/cubicasa_vers_fiches.py) ; ses fiches
# s'AJOUTENT a l'entrainement (jamais a l'examen : leurs dossiers commencent par « cc »). BANQUE_MAX = nombre maximum de fiches.
if os.environ.get("BANQUE"):
    _bj = [os.path.join(dp, f) for dp, _, fs in os.walk(os.environ["BANQUE"]) for f in fs if f == "exercices.jsonl"][0]
    _bf = [json.loads(l) for l in open(_bj, encoding="utf-8") if l.strip()]
    for _f in _bf: _f["image"] = os.path.join(os.path.dirname(_bj), _f["image"])   # chemin absolu : os.path.join(BASE, abs) = abs
    _bf = [f for f in _bf if f.get("v") == 2][:int(os.environ.get("BANQUE_MAX", "1000000"))]
    print("BANQUE :", _bj, "->", len(_bf), "fiches en plus", flush=True)
    fiches += _bf
dossier =lambda f: f["image"].split("/")[-1].split("_")[0]
doss = sorted({dossier(f) for f in fiches})
EXA = os.environ.get("DOSSIER_EXAMEN") or doss[-1]
appr = [f for f in fiches if dossier(f) != EXA]; exa = [f for f in fiches if dossier(f) == EXA]
print("fiches v2 :", len(fiches), "| dossiers :", doss, "| examen :", EXA, "->", len(exa), "fiches | entrainement :", len(appr), flush=True)

CONSIGNE = ("Tu es metreur. Reponds en deux parties. PLAN : le batiment, la piece, ce qu'on s'attend a y trouver, comment "
            "les murs sont dessines, puis les objets que tu utilises (l'etiquette lue, les murs suivis, les portes fermees, "
            "les objets ecartes), en millimes de l'image. REPONSE : le contour de la piece et sa surface.")


def question(f):
    return "%s\n\n%s\n\n%s" % (CONSIGNE, f["legende"], f["question"])


def cible(f):
    return "PLAN : %s\nREPONSE : %s" % (f["plan"], f["reponse"])


def points(c):
    """28/11 : run v2 plante (TypeError list - int) sur un contour mal forme ecrit par l'IA -> on ne garde que des
    points [x, y] numeriques ; sinon contour illisible (= pas de contour, compte comme faux)."""
    try:
        P = [(float(p[0]), float(p[1])) for p in c if isinstance(p, (list, tuple)) and len(p) >= 2
             and all(isinstance(v, (int, float)) for v in p[:2])]
        return P if len(P) == len(c) else []
    except Exception:
        return []


def aire(c):
    c = points(c or [])
    return abs(sum(c[i][0] * c[i - 1][1] - c[i - 1][0] * c[i][1] for i in range(len(c)))) / 2 if len(c) >= 3 else 0.0


def liste_apres(txt, mot):
    i = txt.find(mot)
    if i < 0: return None
    j = txt.find("[", i); prof = 0
    if j < 0: return None
    for q in range(j, len(txt)):
        prof += {"[": 1, "]": -1}.get(txt[q], 0)
        if prof == 0:
            try: return json.loads(txt[j:q + 1])
            except Exception: return None
    return None


def surface_ecrite(f):
    return float(re.search(r"surface ecrite ([\d.]+)", f["plan"]).group(1))


# 28/11 : SUJETS = entrainement DECOUPE (idee du porteur : des specialistes, puis on fusionne). Chaque fiche donne un
# exercice par sujet : tout (l'ancien, plan + contour), etiquette (ou est-elle), murs (lesquels entourent la piece),
# tri (mur / objet interieur / cote), contour (murs donnes -> fermer le contour). SUJETS=murs,tri = melange de deux.
SUJETS = os.environ.get("SUJETS", "tout").split(",")
FIN = {"tout": "Contour", "etiquette": "ETIQUETTE", "murs": "MURS", "tri": "COTES", "contour": "Contour", "tri_visuel": None}
# 28/11 matin : l'IA ne sait pas ecrire des coordonnees (etiquette 0/16 base, 1/16 entrainee) -> « tri_visuel » : les traits
# sont DESSINES en couleur et numerotes sur l'image (methode « set of marks ») ; l'IA dit seulement MUR / OBJET / COTE.
COULEURS = [(230, 25, 75), (60, 180, 75), (0, 130, 200), (245, 130, 48), (145, 30, 180), (240, 50, 230)]


# 28/11 soir : BUG CORRIGE -- les traits etaient dessines en millimes de W (x) et de H (y) alors que les fiches sont en
# millimes du PLUS GRAND cote : sur une image non carree, la marque tombait a cote du trait (47 % des murs, 59 % des objets
# hors de tout dessin ; 10 % et 29 % une fois corrige). Tous les entrainements tri_visuel d avant sont a refaire.
def marques(f, t=0):
    """t = numero du tirage (28/11 : TIRAGES=3 -> 3 choix de traits differents par fiche ; t=0 = celui de l'examen)."""
    p = f["pensee"]; r = random.Random(f["image"] + "tv" + (str(t) if t else ""))
    def pris(L, k):
        L = [t for t in L if isinstance(t, list) and len(t) >= 4]; r.shuffle(L); return L[:k]
    T = [(t, "MUR") for t in pris(p.get("murs", []), 2)] + [(t, "OBJET") for t in pris(p.get("exclus", []), 2)] + \
        [(t, "COTE") for t in pris(p.get("cotes", []), 2)]
    r.shuffle(T); return T


DESSIN = os.environ.get("DESSIN", "trait")
# 28/11 soir : CAUSE TROUVEE -- le carre numerote (34 px) pose au milieu du trait cachait 43 % des traits d'examen, et
# le trait peint en couleur effacait ce qui distingue un mur (epais, hachure), une cote, un meuble. DESSIN=cadre : un
# cadre fin de couleur AUTOUR du trait (le dessin d'origine reste visible) et le numero A COTE, a une place libre.


def dessiner_cadre(im, T):
    from PIL import ImageDraw
    im = im.copy(); d = ImageDraw.Draw(im); W, H = im.size; M, S = 7, 24
    cadres = []
    for t, _ in T:
        S = max(W, H) / 1000; x0, y0, x1, y1 = t[0] * S, t[1] * S, t[2] * S, t[3] * S   # 28/11 : BUG -- millimes du PLUS GRAND cote (exercices_plans.py), pas W et H
        cadres.append([min(x0, x1) - M, min(y0, y1) - M, max(x0, x1) + M, max(y0, y1) + M])
    pris = []
    def libre(b):
        if b[0] < 0 or b[1] < 0 or b[2] > W or b[3] > H: return False
        inter = lambda a, c: a[0] < c[2] and c[0] < a[2] and a[1] < c[3] and c[1] < a[3]
        return not any(inter(b, c) for c in pris) and not any(inter(b, c) for c in cadres)
    for i, b in enumerate(cadres):
        c = COULEURS[i % 6]; d.rectangle(b, outline=c, width=3)
        mx, my = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        places = [(b[0] - S - 2, b[1] - S - 2), (b[2] + 2, b[1] - S - 2), (b[0] - S - 2, b[3] + 2), (b[2] + 2, b[3] + 2),
                  (mx - S / 2, b[1] - S - 2), (mx - S / 2, b[3] + 2), (b[0] - S - 2, my - S / 2), (b[2] + 2, my - S / 2)]
        for k in range(1, 4):   # puis de plus en plus loin si tout est pris
            places += [(x + dx * k * S, y + dy * k * S) for x, y in places[:8] for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1))]
        pos = next((p for p in places if libre([p[0], p[1], p[0] + S, p[1] + S])), places[0])
        e = [pos[0], pos[1], pos[0] + S, pos[1] + S]; pris.append(e)
        d.rectangle(e, fill=c, outline=(0, 0, 0), width=1)
        d.text(((e[0] + e[2]) / 2, (e[1] + e[3]) / 2), str(i + 1), fill=(255, 255, 255), font=POLICE_PETITE, anchor="mm")
    return im


def dessiner_longe(im, T):
    """28/11 soir : DESSIN=longe -- le trait peint PAR-DESSUS effacait l'epaisseur et les bouts (les indices des regles) ;
    le cadre n'apprenait rien. Ici : un trait de couleur fin (3 px) PARALLELE au trait, a 7 px a cote ; numero (22 px) au-dela
    du premier bout, dans le prolongement. Le dessin du plan reste intact."""
    from PIL import ImageDraw
    im = im.copy(); d = ImageDraw.Draw(im); W, H = im.size; S = max(W, H) / 1000; R = 11
    for i, (t, _) in enumerate(T):
        x0, y0, x1, y1 = t[0] * S, t[1] * S, t[2] * S, t[3] * S; c = COULEURS[i % 6]
        L = math.hypot(x1 - x0, y1 - y0) or 1; ux, uy = (x1 - x0) / L, (y1 - y0) / L; nx, ny = -uy * 7, ux * 7
        d.line([x0 + nx, y0 + ny, x1 + nx, y1 + ny], fill=c, width=3)
        cx = min(max(x0 - ux * (R + 4) + nx, R), W - R); cy = min(max(y0 - uy * (R + 4) + ny, R), H - R)
        d.rectangle([cx - R, cy - R, cx + R, cy + R], fill=c, outline=(0, 0, 0), width=1)
        d.text((cx, cy), str(i + 1), fill=(255, 255, 255), font=POLICE_PETITE, anchor="mm")
    return im


def dessiner(im, T):
    if DESSIN == "cadre": return dessiner_cadre(im, T)
    if DESSIN == "longe": return dessiner_longe(im, T)
    from PIL import ImageDraw
    im = im.copy(); d = ImageDraw.Draw(im); W, H = im.size
    for i, (t, _) in enumerate(T):
        S = max(W, H) / 1000; x0, y0, x1, y1 = t[0] * S, t[1] * S, t[2] * S, t[3] * S; c = COULEURS[i % 6]   # 28/11 : BUG corrige -- millimes du PLUS GRAND cote (exercices_plans.py), pas W et H
        d.line([x0, y0, x1, y1], fill=c, width=5); mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        # 28/11 : chiffre de 8 px (~5 px apres reduction a 512) = illisible -> specialiste 3/16 ; chiffre de 26 px
        d.rectangle([mx - 17, my - 17, mx + 17, my + 17], fill=c, outline=(0, 0, 0), width=2)
        d.text((mx, my), str(i + 1), fill=(255, 255, 255), font=POLICE, anchor="mm")
    return im


try:
    from PIL import ImageFont
    POLICE = ImageFont.load_default(size=26); POLICE_PETITE = ImageFont.load_default(size=19)
except Exception:
    POLICE = POLICE_PETITE = None
NOMS_COULEURS = ["rouge", "vert", "bleu", "orange", "violet", "rose"]


RAISON = os.environ.get("RAISON") == "1"
# 28/11 soir : REGLES=1 -> regles « glissees a l'oreille » pour le tri, ECRITES APRES AVOIR REGARDE nos plans (zooms de 6 murs,
# 6 objets, 6 cotes par classe, fiches controlees) : ce qui distingue vraiment les classes sur NOS dessins. Remarque : la classe
# OBJET de nos fiches contient aussi textes, axes, pointilles et symboles (pas seulement des meubles) -> la regle le dit.
REGLES = os.environ.get("REGLES") == "1"
REGLES_TRI = ("Regles pour reconnaitre les traits d'un plan d'architecte :\n"
              "- MUR : une BANDE epaisse (deux traits paralleles serres, souvent remplie de gris ou de noir, ou hachuree) qui "
              "longe le bord de la piece et la separe d'un autre espace. C'est le trait le plus epais du plan.\n"
              "- COTE : un trait TRES FIN et droit avec un NOMBRE ecrit le long (une mesure, ex. 1,36 ou 2,07) ; a ses deux bouts, "
              "un petit tiret en biais, un point ou une petite fleche. Souvent parallele a un mur, dedans ou dehors la piece.\n"
              "- OBJET : tout le reste a l'interieur de la piece : contour fin d'un meuble ou d'un appareil (lavabo, WC, lit, "
              "plan de travail), traits en pointilles ou en tirets (axes, elements caches), lettres et chiffres d'une etiquette, symboles.\n"
              "Regarde d'abord l'epaisseur et les bouts du trait, puis ou il est par rapport a la piece.")


def ou_est(f, t):
    """28/11 soir : position du trait t par rapport au contour de la piece (millimes, meme repere) -- comme le metreur :
    un mur LONGE le bord, un objet est DEDANS, une cote TRAVERSE la piece. Decrit ce qu'on voit, pas la classe."""
    C = [p for p in (f.get("contour") or []) if isinstance(p, list) and len(p) >= 2]
    if len(C) < 3: return "pres de la piece"
    def dedans(x, y):
        r = False
        for (x1, y1), (x2, y2) in zip(C, C[1:] + C[:1]):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1): r = not r
        return r
    def d_bord(x, y):
        m = 1e9
        for (x1, y1), (x2, y2) in zip(C, C[1:] + C[:1]):
            L = (x2 - x1) ** 2 + (y2 - y1) ** 2 or 1; u = max(0, min(1, ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / L))
            m = min(m, math.hypot(x - x1 - u * (x2 - x1), y - y1 - u * (y2 - y1)))
        return m
    P = [(t[0] + (t[2] - t[0]) * k / 4, t[1] + (t[3] - t[1]) * k / 4) for k in range(5)]
    if sum(d_bord(x, y) <= 20 for x, y in P) >= 3: return "sur le bord de la piece"
    dd = [dedans(x, y) for x, y in P]
    if all(dd): return "a l'interieur de la piece"
    if any(dd): return "traverse la piece"
    return "en dehors de la piece"


def nom(f):
    m = re.search(r"«\s*(.+?)\s*»", f["question"]); return m.group(1) if m else "?"


def traits_tri(f):
    p = f["pensee"]; T = [(t, "MUR") for t in p["murs"]] + [(t, "OBJET") for t in p["exclus"]] + [(t, "COTE") for t in p["cotes"]]
    random.Random(f["image"]).shuffle(T); return T


def valable(f, s):
    if s == "tout": return True
    p = f.get("pensee") or {}
    if s == "etiquette": return bool(p.get("etiquette"))
    if s == "murs": return bool(p.get("murs")) and bool(p.get("etiquette"))
    if s == "tri": return len(traits_tri(f)) >= 2 if p else False
    if s == "tri_visuel":
        T = marques(f) if p else []; return len(T) >= 2 and any(e != "MUR" for _, e in T)
    if s == "contour": return bool(p.get("murs")) and len(points(f.get("contour") or liste_apres(f["reponse"], "Contour") or [])) >= 3
    return False


def exemple(f, s, t=0):
    """(question, cible) de la fiche f pour le sujet s."""
    if s == "tout": return question(f), cible(f)
    p = f["pensee"]; S = surface_ecrite(f); tete = "%s\n\n" % f["legende"]
    if s == "etiquette":
        return (tete + "Trouve sur cet extrait de plan l'etiquette de la piece « %s » (%.2f m2 ecrits). Reponds : "
                "ETIQUETTE : [x, y] en millimes de l'image." % (nom(f), S), "ETIQUETTE : %s" % json.dumps(p["etiquette"]))
    if s == "murs":
        return (tete + "La piece « %s » (%.2f m2 ecrits) a son etiquette en %s. Donne les traits de MUR qui l'entourent, "
                "(x0, y0, x1, y1) en millimes de l'image. Reponds : MURS : [[x0, y0, x1, y1], ...]"
                % (nom(f), S, json.dumps(p["etiquette"])), "MURS : %s" % json.dumps(p["murs"]))
    if s == "tri":
        T = traits_tri(f)
        q = (tete + "Autour de la piece « %s », voici des traits (x0, y0, x1, y1) en millimes de l'image : %s. Pour chacun, "
             "dis si c'est un MUR, un OBJET a l'interieur (mobilier, equipement) ou une ligne de COTE. Reponds : "
             "MURS : [numeros] ; OBJETS : [numeros] ; COTES : [numeros]"
             % (nom(f), " ; ".join("%d : %s" % (i, json.dumps(t)) for i, (t, _) in enumerate(T))))
        c = " ; ".join("%sS : %s" % (k, json.dumps([i for i, (_, e) in enumerate(T) if e == k])) for k in ("MUR", "OBJET", "COTE"))
        return q, c
    if s == "tri_visuel":
        T = marques(f, t)
        if REGLES: tete = REGLES_TRI + "\n\n"
        debut = ("Sur l'image, %d traits sont entoures d'un cadre de couleur et numerotes (1 a %d, le numero est a cote "
                 "du cadre) ; la piece « %s » est autour. " if DESSIN == "cadre" else
                 "Sur l'image, %d traits du plan sont reperes chacun par un trait de couleur fin pose JUSTE A COTE de lui, "
                 "parallele, avec son numero (1 a %d) au bout ; le trait a juger est le trait du plan longe, pas le trait de "
                 "couleur ; la piece « %s » est autour. " if DESSIN == "longe" else
                 "Sur l'image, %d traits sont surlignes en couleur et numerotes (1 a %d) ; la piece « %s » est autour. ")
        if RAISON:   # 28/11 soir : l'IA dit OU est le trait par rapport a la piece AVANT de conclure -> on lit sa pensee
            return (tete + (debut + "Les traits : %s. Pour chaque trait numerote, dis d'abord ou il est par rapport a la piece "
                    "(sur le bord, a l'interieur, traverse la piece, ou dehors), puis si c'est un MUR, un OBJET a l'interieur "
                    "(mobilier, equipement) ou une ligne de COTE. Reponds : 1 : sur le bord de la piece -> MUR ; 2 : ...")
                    % (len(T), len(T), nom(f), ", ".join("%d = %s" % (i + 1, NOMS_COULEURS[i % 6]) for i in range(len(T)))),
                    " ; ".join("%d : %s -> %s" % (i + 1, ou_est(f, t), e) for i, (t, e) in enumerate(T)))
        return (tete + (debut + "Les traits : %s. Pour chaque trait numerote, dis si c'est un MUR, un OBJET a l'interieur (mobilier, "
                "equipement) ou une ligne de COTE. Reponds : 1 : MUR ; 2 : OBJET ; ...")
                % (len(T), len(T), nom(f), ", ".join("%d = %s" % (i + 1, NOMS_COULEURS[i % 6]) for i in range(len(T)))),
                " ; ".join("%d : %s" % (i + 1, e) for i, (_, e) in enumerate(T)))
    if s == "contour":
        c = points(f.get("contour") or liste_apres(f["reponse"], "Contour"))
        return (tete + "La piece « %s » (%.2f m2 ecrits), etiquette en %s. Ses murs (x0, y0, x1, y1) : %s ; portes a fermer "
                "au droit du mur : %s. Donne son contour au nu interieur des murs. Reponds : Contour de la piece (millimes "
                "de l'image, x puis y) : [[x, y], ...]" % (nom(f), S, json.dumps(p["etiquette"]), json.dumps(p["murs"]),
                                                          json.dumps(p.get("portes") or [])),
                "Contour de la piece (millimes de l'image, x puis y) : %s" % json.dumps([[round(x), round(y)] for x, y in c]))


def meme_trait(a, b, tol=15):
    try:
        a, b = [float(v) for v in a[:4]], [float(v) for v in b[:4]]
    except Exception:
        return False
    d = lambda u, v: max(abs(u[0] - v[0]), abs(u[1] - v[1]), abs(u[2] - v[2]), abs(u[3] - v[3]))
    return min(d(a, b), d(a, b[2:] + b[:2])) <= tol


def noter(f, s, rep):
    """note de 0 a 1 et juste (bool) de la reponse rep de l'IA, pour le sujet s (tout / contour : surface a 1 %)."""
    p = f.get("pensee") or {}
    if s in ("tout", "contour"):
        vrai = f.get("contour") or liste_apres(f["reponse"], "Contour"); S = surface_ecrite(f)
        k2 = S / aire(vrai) if aire(vrai) else 0
        sien = liste_apres(rep.split("REPONSE :")[-1], "Contour") or []
        Sm = aire(sien) * k2 if len(points(sien)) >= 3 else None
        e = abs(Sm / S - 1) if Sm else 1.0
        return max(0.0, 1 - e / 0.1), e <= 0.01
    if s == "etiquette":
        e = liste_apres(rep, "ETIQUETTE")
        try: d = math.dist([float(v) for v in e[:2]], p["etiquette"])
        except Exception: d = 999
        return max(0.0, 1 - d / 60), d <= 20
    if s == "murs":
        sien = liste_apres(rep, "MURS") or []; sien = [t for t in sien if isinstance(t, list) and len(t) >= 4]
        if not sien: return 0.0, False
        r = sum(any(meme_trait(t, u) for u in sien) for t in p["murs"]) / len(p["murs"])
        q = sum(any(meme_trait(u, t) for t in p["murs"]) for u in sien) / len(sien)
        F1 = 2 * r * q / (r + q) if r + q else 0.0
        return F1, F1 >= 0.8
    if s == "tri_visuel":
        T = marques(f); dit = {}
        # 28/11 soir : avec RAISON=1 la reponse est « 1 : sur le bord de la piece -> MUR ; ... » (raison avant le mot)
        for i, e in re.findall(r"(\d+)\s*:[^;:]*?(MUR|OBJET|COTE)", rep): dit.setdefault(int(i) - 1, e)
        bon = sum(dit.get(i) == e for i, (_, e) in enumerate(T)) / len(T)
        return bon, bon == 1.0
    if s == "tri":
        T = traits_tri(f); dit = {}
        for k in ("MUR", "OBJET", "COTE"):
            for i in (liste_apres(rep, k + "S") or []):
                if isinstance(i, int): dit.setdefault(i, k)
        bon = sum(dit.get(i) == e for i, (_, e) in enumerate(T)) / len(T)
        return bon, bon == 1.0


if SEC:
    for s in SUJETS:
        ok = [f for f in appr if valable(f, s)]; f = ok[0]; q, c = exemple(f, s)
        print("=== sujet %s : %d fiches d'entrainement, %d d'examen ===\n%s\n>>> %s\n(note de la cible juste : %s)"
              % (s, len(ok), sum(valable(g, s) for g in exa), q[-500:], c[:400], noter(f, s, c)))
    f = appr[0]; print("--- exemple ---\n", question(f)[:400], "\n>>>\n", cible(f)[:600])
    c = f.get("contour") or liste_apres(f["reponse"], "Contour"); print("aire millimes", aire(c), "| ecrite", surface_ecrite(f))
    sys.exit(0)

# 2) modele (methode du carnet unsloth)
from unsloth import FastVisionModel
from PIL import Image
import torch
if EXAMEN_SEUL:
    model, tok = FastVisionModel.from_pretrained(EXAMEN_SEUL, load_in_4bit=True)
else:
    model, tok = FastVisionModel.from_pretrained(MODELE, load_in_4bit=True, use_gradient_checkpointing="unsloth")
    model = FastVisionModel.get_peft_model(model, finetune_vision_layers=True, finetune_language_layers=True,
                                           finetune_attention_modules=True, finetune_mlp_modules=True,
                                           r=16, lora_alpha=16, lora_dropout=0, bias="none", random_state=3407)


def msg(f, s="tout", avec_reponse=True, t=0):
    im = Image.open(os.path.join(BASE, f["image"])).convert("RGB"); q, c = exemple(f, s, t)
    if s == "tri_visuel": im = dessiner(im, marques(f, t))
    m = [{"role": "user", "content": [{"type": "text", "text": q}, {"type": "image", "image": im}]}]
    if avec_reponse: m.append({"role": "assistant", "content": [{"type": "text", "text": c}]})
    return {"messages": m}


if not EXAMEN_SEUL:   # 28/11 : EXAMEN_SEUL=<dossier lora> -> pas d'entrainement, examen de l'IA deja entrainee
    TIRAGES = int(os.environ.get("TIRAGES", "1"))
    data = [msg(f, s, t=t) for s in SUJETS for f in appr if valable(f, s) for t in range(TIRAGES if s == "tri_visuel" else 1)]
    random.Random(3407).shuffle(data)
    print("exercices d'entrainement :", len(data), "| sujets :", SUJETS, flush=True)
    from unsloth.trainer import UnslothVisionDataCollator
    from trl import SFTTrainer, SFTConfig
    from transformers import TrainerCallback
    # 28/11 soir : SUIVI DE LA PENSEE PENDANT L'ENTRAINEMENT (demande du porteur : voir les problemes a meme sa pensee, sans
    # un test par cause). Tous les SUIVI_PAS pas (et au pas 0) : l'IA repond aux MEMES 6 fiches d'examen + 4 d'entrainement ;
    # tout est ecrit dans suivi_pensee.jsonl et au journal (lignes « SUIVI »). Avec RAISON=1 on separe deux erreurs :
    #   VOIR  : elle place mal le trait (bord / interieur / traverse / dehors) -> probleme de lecture de l'image ;
    #   DECIDER : elle le place bien mais conclut mal -> probleme de logique (bord -> mur, dedans -> objet, traverse -> cote).
    SUIVI = int(os.environ.get("SUIVI_PAS", "0")); cbs = []
    if SUIVI and "tri_visuel" in SUJETS:
        SUIVI_F = [("examen", g) for g in [h for h in exa if valable(h, "tri_visuel")][:6]] + \
                  [("appr", g) for g in [h for h in appr if valable(h, "tri_visuel")][:4]]
        g_suivi = open(os.path.join(SORTIE, "suivi_pensee.jsonl"), "w", encoding="utf-8")
        POS = r"(sur le bord|a l'interieur|traverse|en dehors|pres de)"

        def sonder(pas):
            try:
                FastVisionModel.for_inference(model); B = {"examen": [], "appr": []}; vu = [0, 0]; dec = [0, 0]
                for cle, f in SUIVI_F:
                    im = dessiner(Image.open(os.path.join(BASE, f["image"])).convert("RGB"), marques(f)); q, c = exemple(f, "tri_visuel")
                    txt = tok.apply_chat_template([{"role": "user", "content": [{"type": "text", "text": q}, {"type": "image"}]}], add_generation_prompt=True)
                    x = tok(im, txt, add_special_tokens=False, return_tensors="pt").to("cuda")
                    with torch.no_grad():
                        out = model.generate(**x, max_new_tokens=220 if RAISON else 60, do_sample=False, use_cache=True)
                    rep = tok.decode(out[0][x["input_ids"].shape[1]:], skip_special_tokens=True)
                    note, _ = noter(f, "tri_visuel", rep); B[cle].append(note)
                    if RAISON:   # VOIR (position juste ?) et DECIDER (classe juste quand la position est juste ?)
                        T = marques(f); ses = dict((int(i) - 1, (p, e)) for i, p, e in re.findall(r"(\d+)\s*:\s*[^;]*?" + POS + r"[^;]*?(MUR|OBJET|COTE)", rep))
                        for i, (t, e) in enumerate(T):
                            if i in ses:
                                okp = ou_est(f, t).startswith(ses[i][0]); vu[0] += okp; vu[1] += 1
                                if okp: dec[0] += ses[i][1] == e; dec[1] += 1
                    g_suivi.write(json.dumps({"pas": pas, "cle": cle, "image": f["image"], "reponse": rep, "attendu": c, "note": note}, ensure_ascii=False) + "\n")
                    print("SUIVI pas %d | %-6s %-28s note %.2f | IA : %s | VRAI : %s" % (pas, cle, f["image"].split("/")[-1][:28], note,
                          rep[:240].replace("\n", " / "), c[:240]), flush=True)
                g_suivi.flush()
                print("SUIVI pas %d | BILAN examen %.2f | appr %.2f%s" % (pas, sum(B["examen"]) / max(1, len(B["examen"])),
                      sum(B["appr"]) / max(1, len(B["appr"])), (" | VOIR (position juste) %d/%d | DECIDER (classe juste si position juste) %d/%d"
                      % (vu[0], vu[1], dec[0], dec[1])) if RAISON else ""), flush=True)
            except Exception as ex:
                print("SUIVI ERREUR pas %d : %s" % (pas, str(ex)[:300]), flush=True)
            finally:
                FastVisionModel.for_training(model)

        class Suivi(TrainerCallback):
            def on_train_begin(self, args, state, control, **kw): sonder(0)
            def on_step_end(self, args, state, control, **kw):
                if state.global_step % SUIVI == 0: sonder(state.global_step)
        cbs = [Suivi()]
    FastVisionModel.for_training(model)
    tr = SFTTrainer(model=model, tokenizer=tok, callbacks=cbs, data_collator=UnslothVisionDataCollator(model, tok, resize=os.environ.get("RESIZE", "max")), train_dataset=data,
                    args=SFTConfig(per_device_train_batch_size=2, gradient_accumulation_steps=4, warmup_steps=5, max_steps=PAS,
                                   learning_rate=LR, logging_steps=5, max_grad_norm=1.0, optim="adamw_8bit", weight_decay=0.01,
                                   lr_scheduler_type="linear", seed=3407, output_dir=os.path.join(SORTIE, "points"),
                                   report_to="none", remove_unused_columns=False, dataset_text_field="",
                                   dataset_kwargs={"skip_prepare_dataset": True}, max_length=LONG))
    t0 = time.time(); st = tr.train()
    print("ENTRAINEMENT FINI | %.0f min | perte finale %.3f" % ((time.time() - t0) / 60, st.training_loss), flush=True)
    # 28/11 : run v2 -> aucune perte par pas dans le journal (unsloth n'imprime pas les logs hors carnet) : on les ecrit
    json.dump(tr.state.log_history, open(os.path.join(SORTIE, "pertes.json"), "w"))
    for h in tr.state.log_history:
        if "loss" in h: print("pas %s | perte %.3f | grad %s" % (h.get("step"), h["loss"], h.get("grad_norm")), flush=True)
    model.save_pretrained(os.path.join(SORTIE, "lora")); tok.save_pretrained(os.path.join(SORTIE, "lora"))

# 28/11 matin : CAUSE TROUVEE -- unsloth reduisait les images a 512 px de large a l'ENTRAINEMENT (resize="min" par defaut)
# alors que l'examen les passe ENTIERES (jusqu'a 768 px) -> echelle differente entre apprentissage et examen, depuis la v1.
# Desormais RESIZE=max (aucune reduction) : meme image a l'entrainement et a l'examen.
# 3) examen sur le dossier jamais vu, SUJET PAR SUJET (28/11) : tout / contour = surface du contour de l'IA a 1 % de
# l'ecrit ; etiquette = a 20 millimes ; murs = F1 >= 0,8 (trait retrouve a 15 millimes) ; tri = tous les traits bien ranges.
# EXAMEN_SUJETS=etiquette,murs,tri,contour pour noter un specialiste aussi sur les autres sujets (defaut : ses SUJETS).
FastVisionModel.for_inference(model)
from transformers import StoppingCriteria, StoppingCriteriaList


class ArretListe(StoppingCriteria):
    """arrete d'ecrire des que la liste qui suit le dernier mot attendu est fermee (meme note, moins de mots)."""
    def __init__(self, n0, mot, apres=None): self.n0, self.mot, self.apres = n0, mot, apres
    def __call__(self, ids, scores, **kw):
        t = tok.decode(ids[0][self.n0:], skip_special_tokens=True)
        if self.apres:
            if self.apres not in t: return False
            t = t.split(self.apres)[-1]
        return liste_apres(t, self.mot) is not None


g_inc = open(os.path.join(SORTIE, "examen_modele.jsonl"), "w", encoding="utf-8")   # ecrit au fur et a mesure
res = []; bilan = {}
# 28/11 : EXAMEN_APPR=1 -> note aussi 16 fiches D'ENTRAINEMENT (« appr:<sujet> ») : appris par coeur ou rien appris ?
EXS = [(s, s, exa) for s in os.environ.get("EXAMEN_SUJETS", ",".join(SUJETS)).split(",")]
if os.environ.get("EXAMEN_APPR") == "1": EXS += [("appr:" + s, s, appr) for s, _, _ in EXS]
for cle, s, lot in EXS:
    n_ok = 0; notes = []
    for f in [g for g in lot if valable(g, s)][:N_EXA]:
        im = Image.open(os.path.join(BASE, f["image"])).convert("RGB"); q, _ = exemple(f, s)
        if s == "tri_visuel": im = dessiner(im, marques(f))
        # 28/11 : MEME ORDRE qu'a l'entrainement (texte puis image) ; avant : image puis texte (carnet unsloth) = decalage
        m = [{"role": "user", "content": [{"type": "text", "text": q}, {"type": "image"}]}]
        txt = tok.apply_chat_template(m, add_generation_prompt=True)
        x = tok(im, txt, add_special_tokens=False, return_tensors="pt").to("cuda")
        arret = ArretListe(x["input_ids"].shape[1], FIN[s], "REPONSE" if s == "tout" else None)
        out = model.generate(**x, max_new_tokens=900 if s in ("tout", "contour") else ((220 if RAISON else 80) if s == "tri_visuel" else 400), use_cache=True, do_sample=False,
                             repetition_penalty=1.05, no_repeat_ngram_size=12,
                             stopping_criteria=StoppingCriteriaList([arret]) if FIN[s] and os.environ.get("ARRET_CONTOUR", "1") == "1" else None)
        rep = tok.decode(out[0][x["input_ids"].shape[1]:], skip_special_tokens=True)
        note, juste = noter(f, s, rep); n_ok += juste; notes.append(note)
        res.append({"sujet": cle, "image": f["image"], "legende": f["legende"], "question": q, "reponse": rep,
                    "note": note, "juste": juste, "surface_ecrite": surface_ecrite(f), "v": "modele",
                    "plan": rep.split("REPONSE :")[0].replace("PLAN :", "").strip() if s == "tout" else "",
                    "juste_1pc": juste if s in ("tout", "contour") else None})
        g_inc.write(json.dumps(res[-1], ensure_ascii=False) + "\n"); g_inc.flush()
        print("%-9s %-46s note %.2f %s | %s" % (cle, f["image"][4:50], note, "JUSTE" if juste else "", rep[:160].replace("\n", " / ")), flush=True)
    bilan[cle] = {"fiches": len(notes), "justes": n_ok, "note_moyenne": round(sum(notes) / len(notes), 3) if notes else None}
    print("EXAMEN %s dossier %s : %d fiches | justes : %d | note moyenne %s" % (cle, EXA, len(notes), n_ok, bilan[cle]["note_moyenne"]), flush=True)
json.dump(res, open(os.path.join(SORTIE, "examen_modele.json"), "w", encoding="utf-8"), ensure_ascii=False)
json.dump(bilan, open(os.path.join(SORTIE, "bilan_sujets.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
g_inc.close()
print("BILAN PAR SUJET :", json.dumps(bilan, ensure_ascii=False), flush=True)
