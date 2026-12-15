# -*- coding: utf-8 -*-
# =============================================================================
# str_ifc_geom.py - Lecture DIRECTE de la geometrie a facettes d'un IFC.
#
# POURQUOI CE MODULE
# ------------------
# Les logiciels d'assemblage (IdeaConnection...) exportent platines, boulons
# et soudures en IfcFacetedBrep. L'importeur IFC de Revit en fait des elements
# que l'export SAT ne sait pas sortir (fichier SAT vide), et toutes les faces
# y sont declarees avec une orientation inversee (.F.). Plutot que de passer
# par Revit, on lit ici les facettes dans le texte du fichier, on applique les
# placements, et on rend des listes de points pretes a etre transformees en
# solides par TessellatedShapeBuilder.
#
# Geometrie prise en charge (le reste leve NonSupporte, pour que l'outil
# appelant se replie sur une autre voie) :
#   IfcFacetedBrep, IfcFacetedBrepWithVoids (coque exterieure),
#   IfcShellBasedSurfaceModel, IfcFaceBasedSurfaceModel,
#   IfcMappedItem (+ IfcCartesianTransformationOperator3D),
#   IfcBooleanResult / IfcBooleanClippingResult DIFFERENCE ou UNION entre
#   volumes a facettes (coupe d'extremite d'un tube : le second operande est
#   rendu comme "decoupe", a soustraire par l'appelant),
#   IfcLocalPlacement / IfcAxis2Placement3D, IfcRelVoidsElement.
#
# Ne depend NI de l'API Revit NI de WPF. IronPython 2.7 et Python 3.
# Toutes les coordonnees rendues sont en METRES, dans le repere du projet IFC.
# =============================================================================

import math

import str_ifc_analyse
from str_ifc_analyse import decouper_arguments, texte_step

try:
    unicode
except NameError:  # Python 3
    unicode = str


class NonSupporte(Exception):
    """Representation geometrique que ce module ne sait pas lire."""
    pass


# Entites spatiales et ouvertures : jamais converties en solide autonome.
_NON_PRODUITS = set("""
IFCSITE IFCBUILDING IFCBUILDINGSTOREY IFCSPACE IFCOPENINGELEMENT
IFCOPENINGSTANDARDCASE IFCGRID IFCANNOTATION IFCVIRTUALELEMENT
""".split())

_IDENTITE = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0))


# =============================================================================
# Algebre 3x4
# =============================================================================
def _mul(a, b):
    """Composition : (a o b)(p) = a(b(p))."""
    r = []
    for i in range(3):
        ai = a[i]
        r.append((
            ai[0] * b[0][0] + ai[1] * b[1][0] + ai[2] * b[2][0],
            ai[0] * b[0][1] + ai[1] * b[1][1] + ai[2] * b[2][1],
            ai[0] * b[0][2] + ai[1] * b[1][2] + ai[2] * b[2][2],
            ai[0] * b[0][3] + ai[1] * b[1][3] + ai[2] * b[2][3] + ai[3],
        ))
    return tuple(r)


def _appliquer(m, p):
    x, y, z = p
    return (m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3],
            m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3],
            m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3])


def _norme(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-12:
        return None
    return (v[0] / n, v[1] / n, v[2] / n)


def _vect(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _scal(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _repere(origine, axe_z, axe_x, echelle=1.0):
    """Matrice 3x4 d'un repere (colonnes X, Y, Z, origine)."""
    z = _norme(axe_z) if axe_z else None
    if z is None:
        z = (0.0, 0.0, 1.0)
    x = axe_x if axe_x else (1.0, 0.0, 0.0)
    d = _scal(x, z)
    x = _norme((x[0] - d * z[0], x[1] - d * z[1], x[2] - d * z[2]))
    if x is None:
        # X colineaire a Z : on prend un axe quelconque orthogonal
        autre = (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0)
        d = _scal(autre, z)
        x = _norme((autre[0] - d * z[0], autre[1] - d * z[1],
                    autre[2] - d * z[2]))
    y = _vect(z, x)
    e = echelle
    o = origine or (0.0, 0.0, 0.0)
    return ((x[0] * e, y[0] * e, z[0] * e, o[0]),
            (x[1] * e, y[1] * e, z[1] * e, o[1]),
            (x[2] * e, y[2] * e, z[2] * e, o[2]))


# =============================================================================
# Modele : entites brutes, lues a la demande
# =============================================================================
class Modele(object):
    """Fichier IFC charge en memoire : '#12' -> (classe, corps brut)."""

    def __init__(self, chemin):
        self.chemin = chemin
        self.brut = {}
        self.par_classe = {}
        self._args = {}
        self._placements = {}
        self._points = {}
        self._decoupes = []     # coques a soustraire du produit en cours
        dans_donnees = False
        for instr, _l in str_ifc_analyse._instructions(
                str_ifc_analyse._lignes(chemin)):
            if not dans_donnees:
                if instr[:4].upper() == u"DATA":
                    dans_donnees = True
                continue
            if instr[0] != u"#":
                continue
            egal = instr.find(u"=")
            par = instr.find(u"(", egal + 1)
            if egal < 0 or par < 0:
                continue
            ident = instr[:egal].strip()
            classe = instr[egal + 1:par].strip().upper()
            self.brut[ident] = (classe, instr[par:].rstrip(u";").strip())
            self.par_classe.setdefault(classe, []).append(ident)
        self.facteur = self._facteur_metre()

    # ---- acces -----------------------------------------------------------
    def classe(self, ident):
        e = self.brut.get(ident)
        return e[0] if e else None

    def args(self, ident):
        a = self._args.get(ident)
        if a is None:
            a = decouper_arguments(self.brut[ident][1])
            if len(a) == 1 and isinstance(a[0], list):
                a = a[0]
            self._args[ident] = a
        return a

    def _ref(self, jeton):
        """Jeton -> identifiant '#n' ou None."""
        if isinstance(jeton, (str, unicode)) and jeton.startswith(u"#"):
            return jeton
        return None

    def _facteur_metre(self):
        for ident in self.par_classe.get("IFCUNITASSIGNMENT", []):
            refs = self.args(ident)
            refs = refs[0] if refs and isinstance(refs[0], list) else refs
            for r in refs:
                if self._ref(r) and r in self.brut:
                    _lib, f = str_ifc_analyse._unite_longueur(
                        self.classe(r), self.args(r))
                    if f:
                        return f
        return 1.0

    # ---- primitives ------------------------------------------------------
    def triplet(self, ident):
        """IfcCartesianPoint / IfcDirection -> (x, y, z), mis en cache."""
        p = self._points.get(ident)
        if p is None:
            corps = self.brut[ident][1]
            d = corps.find(u"((")
            f = corps.find(u"))", d)
            vals = [float(v) for v in corps[d + 2:f].split(u",")]
            while len(vals) < 3:
                vals.append(0.0)
            p = (vals[0], vals[1], vals[2])
            self._points[ident] = p
        return p

    def axe2(self, ident):
        """IfcAxis2Placement3D (ou 2D) -> matrice."""
        if not ident or ident not in self.brut:
            return _IDENTITE
        a = self.args(ident)
        o = self.triplet(a[0]) if self._ref(_arg(a, 0)) else None
        if self.classe(ident) == "IFCAXIS2PLACEMENT2D":
            x = self.triplet(a[1]) if self._ref(_arg(a, 1)) else None
            return _repere(o, None, x)
        z = self.triplet(a[1]) if self._ref(_arg(a, 1)) else None
        x = self.triplet(a[2]) if self._ref(_arg(a, 2)) else None
        return _repere(o, z, x)

    def placement(self, ident):
        """IfcLocalPlacement -> matrice vers le repere du projet."""
        if not ident or ident not in self.brut:
            return _IDENTITE
        m = self._placements.get(ident)
        if m is not None:
            return m
        if self.classe(ident) != "IFCLOCALPLACEMENT":
            raise NonSupporte(self.classe(ident))
        a = self.args(ident)
        parent = self.placement(self._ref(_arg(a, 0)))
        m = _mul(parent, self.axe2(self._ref(_arg(a, 1))))
        self._placements[ident] = m
        return m

    def operateur(self, ident):
        """IfcCartesianTransformationOperator3D -> matrice."""
        if not ident or ident not in self.brut:
            return _IDENTITE
        classe = self.classe(ident)
        if not classe.startswith("IFCCARTESIANTRANSFORMATIONOPERATOR3D"):
            raise NonSupporte(classe)
        a = self.args(ident)
        x = self.triplet(a[0]) if self._ref(_arg(a, 0)) else None
        o = self.triplet(a[2]) if self._ref(_arg(a, 2)) else None
        ech = 1.0
        try:
            if _arg(a, 3) not in (None, u"$", u"*"):
                ech = float(a[3])
        except (TypeError, ValueError):
            ech = 1.0
        z = self.triplet(a[4]) if self._ref(_arg(a, 4)) else None
        if classe.endswith("NONUNIFORM"):
            raise NonSupporte(classe)
        return _repere(o, z, x, ech)

    # ---- faces -----------------------------------------------------------
    def _boucle(self, ident_bound):
        """IfcFaceBound / IfcFaceOuterBound -> (points, est_exterieure)."""
        classe = self.classe(ident_bound)
        corps = self.brut[ident_bound][1]
        # '(#12,.T.)' : decoupe a la main, il y en a des milliers
        interieur = corps.strip(u"()")
        ref, _sep, sens = interieur.partition(u",")
        ref = ref.strip()
        if self.classe(ref) != "IFCPOLYLOOP":
            raise NonSupporte(self.classe(ref))
        c = self.brut[ref][1]
        d = c.find(u"((")
        f = c.find(u"))", d)
        pts = [self.triplet(r.strip()) for r in c[d + 2:f].split(u",")]
        if u".F." in sens.upper():
            pts.reverse()
        return pts, classe == "IFCFACEOUTERBOUND"

    def _faces_de(self, ident_coque, matrice):
        """Coque (closed/open shell, connected face set) -> faces transformees."""
        c = self.brut[ident_coque][1]
        d = c.find(u"((")
        f = c.find(u"))", d)
        faces = []
        for ref_face in c[d + 2:f].split(u","):
            ref_face = ref_face.strip()
            cf = self.brut[ref_face][1]
            d2 = cf.find(u"((")
            f2 = cf.find(u"))", d2)
            ext = []
            trous = []
            for ref_b in cf[d2 + 2:f2].split(u","):
                pts, exterieure = self._boucle(ref_b.strip())
                pts = [_appliquer(matrice, p) for p in pts]
                if exterieure and not ext:
                    ext = pts
                else:
                    trous.append(pts)
            if not ext and trous:
                ext = trous.pop(0)
            if len(ext) >= 3:
                faces.append([ext] + trous)
        return faces

    def coques_item(self, ident, matrice):
        """Item de representation -> liste de coques (listes de faces)."""
        classe = self.classe(ident)
        a = self.args(ident)
        if classe in ("IFCFACETEDBREP", "IFCFACETEDBREPWITHVOIDS"):
            return [self._faces_de(a[0], matrice)]
        if classe in ("IFCSHELLBASEDSURFACEMODEL", "IFCFACEBASEDSURFACEMODEL"):
            refs = a[0] if isinstance(a[0], list) else [a[0]]
            return [self._faces_de(r, matrice) for r in refs]
        if classe in ("IFCBOOLEANRESULT", "IFCBOOLEANCLIPPINGRESULT"):
            operateur = (a[0] or u"").strip(u".").upper()
            if operateur not in ("DIFFERENCE", "UNION"):
                raise NonSupporte(classe + u" " + operateur)
            premier = self.coques_item(a[1], matrice)
            second = self.coques_item(a[2], matrice)
            if operateur == "UNION":
                return premier + second
            self._decoupes.extend(second)
            return premier
        if classe == "IFCMAPPEDITEM":
            source = self.args(a[0])           # IfcRepresentationMap
            origine = self.axe2(self._ref(_arg(source, 0)))
            m = _mul(matrice, _mul(self.operateur(self._ref(_arg(a, 1))),
                                   origine))
            return self.coques_representation(source[1], m)
        raise NonSupporte(classe)

    def coques_representation(self, ident, matrice):
        """IfcShapeRepresentation -> coques de tous ses items."""
        a = self.args(ident)
        items = a[3] if isinstance(_arg(a, 3), list) else [_arg(a, 3)]
        coques = []
        for it in items:
            if self._ref(it):
                coques.extend(self.coques_item(it, matrice))
        return coques

    def coques_produit(self, ident):
        """Produit -> coques dans le repere du projet, en metres."""
        return self.coques_et_decoupes(ident)[0]

    def coques_et_decoupes(self, ident):
        """Produit -> (coques, coques a soustraire), en metres."""
        self._decoupes = []
        coques = self._coques_produit(ident)
        decoupes = self._decoupes
        self._decoupes = []
        f = self.facteur
        if f != 1.0:
            decoupes = [[[[(p[0] * f, p[1] * f, p[2] * f) for p in boucle]
                          for boucle in face] for face in coque]
                        for coque in decoupes]
        return coques, decoupes

    def _coques_produit(self, ident):
        a = self.args(ident)
        ref_rep = self._ref(_arg(a, 6))
        if not ref_rep:
            return []
        m = self.placement(self._ref(_arg(a, 5)))
        shape = self.args(ref_rep)
        reps = shape[2] if isinstance(_arg(shape, 2), list) else [_arg(shape, 2)]
        corps = []
        autres = []
        for r in reps:
            if not self._ref(r):
                continue
            ra = self.args(r)
            nom = (texte_step(_arg(ra, 1)) or u"").lower()
            if nom in (u"axis", u"footprint", u"box", u"annotation",
                       u"profile", u"surface", u"reference", u"clearance"):
                continue
            (corps if nom == u"body" else autres).append(r)
        coques = []
        for r in (corps or autres):
            coques.extend(self.coques_representation(r, m))
        f = self.facteur
        if f != 1.0:
            coques = [[[[(p[0] * f, p[1] * f, p[2] * f) for p in boucle]
                        for boucle in face] for face in coque]
                      for coque in coques]
        return coques


def _arg(args, index):
    if index < len(args):
        return args[index]
    return None


# =============================================================================
# Nettoyage : composantes connexes, orientation, fermeture
# =============================================================================
def _cle(p, pas=1e-6):
    return (int(round(p[0] / pas)), int(round(p[1] / pas)),
            int(round(p[2] / pas)))


def _nettoyer_boucle(boucle):
    """Retire les points consecutifs confondus."""
    res = []
    for p in boucle:
        if not res or _cle(p) != _cle(res[-1]):
            res.append(p)
    if len(res) > 1 and _cle(res[0]) == _cle(res[-1]):
        res.pop()
    return res


def composantes(faces):
    """
    Separe une coque en volumes disjoints. Deux faces sont du meme volume
    quand elles partagent une arete a deux faces ; deux volumes qui se
    touchent seulement par un sommet ou par une arete commune (4 faces sur
    l'arete, cas des cordons de soudure) restent distincts.
    """
    n = len(faces)
    parent = list(range(n))

    def trouver(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    aretes = {}
    for i, face in enumerate(faces):
        for boucle in face:
            nb = len(boucle)
            for k in range(nb):
                a = _cle(boucle[k])
                b = _cle(boucle[(k + 1) % nb])
                if a == b:
                    continue
                cle = (a, b) if a < b else (b, a)
                aretes.setdefault(cle, []).append(i)
    for liste in aretes.values():
        if len(liste) == 2 and liste[0] != liste[1]:
            ra, rb = trouver(liste[0]), trouver(liste[1])
            if ra != rb:
                parent[rb] = ra
    groupes = {}
    ordre = []
    for i, face in enumerate(faces):
        r = trouver(i)
        if r not in groupes:
            groupes[r] = []
            ordre.append(r)
        groupes[r].append(face)
    return _recoller([groupes[r] for r in ordre])


def _bord(faces):
    """Aretes non orientees portees par une seule face du morceau."""
    compte = {}
    for face in faces:
        for boucle in face:
            nb = len(boucle)
            for k in range(nb):
                a = _cle(boucle[k])
                b = _cle(boucle[(k + 1) % nb])
                if a == b:
                    continue
                cle = (a, b) if a < b else (b, a)
                compte[cle] = compte.get(cle, 0) + 1
    return frozenset(k for k, v in compte.items() if v == 1)


def _recoller(morceaux):
    """
    Reassemble les morceaux ouverts qui ont exactement le meme contour libre.

    Quand deux blocs voisins partagent une face entiere (profile double
    2I, cordons de soudure accoles), les aretes de cette face portent 4 faces
    et chaque bloc sort coupe en deux : 5 faces d'un cote, la face commune
    seule de l'autre. Deux morceaux de meme contour se referment l'un sur
    l'autre ; on apparie d'abord le plus gros avec le plus petit.
    """
    fermes = []
    ouverts = {}      # contour -> [morceaux]
    ordre = []
    for m in morceaux:
        bord = _bord(m)
        if not bord:
            fermes.append(m)
            continue
        if bord not in ouverts:
            ouverts[bord] = []
            ordre.append(bord)
        ouverts[bord].append(m)
    for bord in ordre:
        liste = sorted(ouverts[bord], key=len)
        while len(liste) >= 2:
            gros = liste.pop()          # le plus de faces
            petit = liste.pop(0)        # le moins de faces
            fermes.append(gros + petit)
        fermes.extend(liste)            # morceau reste seul : non ferme
    return fermes


def volume_signe(faces):
    """Volume (m3) par somme de tetraedres ; negatif si faces vers l'interieur."""
    v = 0.0
    for face in faces:
        for boucle in face:
            p0 = boucle[0]
            for i in range(1, len(boucle) - 1):
                a, b = boucle[i], boucle[i + 1]
                v += _scal(p0, _vect(a, b))
    return v / 6.0


def orienter(faces):
    """
    Rend l'orientation des faces coherente, de proche en proche par les aretes
    communes (deux faces voisines doivent parcourir leur arete commune en sens
    opposes). Necessaire : certains exports (IdeaConnection) ecrivent des
    faces orientees au hasard, ce qui empeche d'en faire un solide.
    Retourne une nouvelle liste de faces.
    """
    n = len(faces)
    aretes = {}     # arete non orientee -> [(index_face, sens)]
    for i, face in enumerate(faces):
        for boucle in face:
            nb = len(boucle)
            for k in range(nb):
                a = _cle(boucle[k])
                b = _cle(boucle[(k + 1) % nb])
                if a == b:
                    continue
                if a < b:
                    aretes.setdefault((a, b), []).append((i, 1))
                else:
                    aretes.setdefault((b, a), []).append((i, -1))
    voisins = [[] for _i in range(n)]
    for liste in aretes.values():
        if len(liste) != 2:
            continue        # bord libre ou arete non variete : pas d'info
        (i, si), (j, sj) = liste
        if i == j:
            continue
        # meme sens de parcours => orientations incompatibles
        voisins[i].append((j, si == sj))
        voisins[j].append((i, si == sj))
    retourner = [None] * n
    for depart in range(n):
        if retourner[depart] is not None:
            continue
        retourner[depart] = False
        pile = [depart]
        while pile:
            i = pile.pop()
            for j, incompatible in voisins[i]:
                if retourner[j] is None:
                    retourner[j] = retourner[i] != incompatible
                    pile.append(j)
    res = []
    for face, r in zip(faces, retourner):
        if r:
            res.append([list(reversed(b)) for b in face])
        else:
            res.append(face)
    return res


def est_fermee(faces):
    """True si chaque arete est parcourue une fois dans chaque sens."""
    aretes = {}
    for face in faces:
        for boucle in face:
            n = len(boucle)
            for i in range(n):
                a = _cle(boucle[i])
                b = _cle(boucle[(i + 1) % n])
                aretes[(a, b)] = aretes.get((a, b), 0) + 1
    for (a, b), nb in aretes.items():
        if nb != 1 or aretes.get((b, a), 0) != 1:
            return False
    return bool(aretes)


def preparer(coques):
    """
    Coques brutes -> liste de volumes {"faces", "fermee", "volume"} :
    boucles nettoyees, volumes disjoints separes, faces tournees vers
    l'exterieur.
    """
    volumes = []
    for coque in coques:
        propres = []
        for face in coque:
            f2 = [_nettoyer_boucle(b) for b in face]
            f2 = [b for b in f2 if len(b) >= 3]
            if f2:
                propres.append(f2)
        if not propres:
            continue
        for comp in composantes(propres):
            comp = orienter(comp)
            vol = volume_signe(comp)
            if vol < 0:
                comp = [[list(reversed(b)) for b in face] for face in comp]
                vol = -vol
            volumes.append({"faces": comp, "fermee": est_fermee(comp),
                            "volume": vol})
    return volumes


def boite(volumes):
    """((xmin, ymin, zmin), (xmax, ymax, zmax)) ou None."""
    pts = [p for v in volumes for face in v["faces"] for b in face for p in b]
    if not pts:
        return None
    return (tuple(min(p[i] for p in pts) for i in range(3)),
            tuple(max(p[i] for p in pts) for i in range(3)))


# =============================================================================
# Extraction
# =============================================================================
def extraire(chemin, exclure=()):
    """
    Lit les produits a facettes d'un IFC.

    Retourne {
      "facteur_metre": float,
      "produits": [{"guid", "classe", "nom", "type", "volumes", "ouvertures",
                    "decoupes"}],
      "exclus":   [(classe, nom, guid)]   # classes de `exclure`
    }
    "volumes", "ouvertures" (IfcRelVoidsElement) et "decoupes" (second
    operande d'un IfcBooleanResult DIFFERENCE) sortent de preparer(), en metres.

    Leve NonSupporte si un produit retenu, ou une de ses ouvertures, a une
    geometrie que ce module ne lit pas (extrusion, booleen, courbes...).
    """
    interdit = set(c.upper() for c in exclure)
    m = Modele(chemin)

    # element -> [ouvertures]
    vides = {}
    for ident in m.par_classe.get("IFCRELVOIDSELEMENT", []):
        a = m.args(ident)
        el, ouv = m._ref(_arg(a, 4)), m._ref(_arg(a, 5))
        if el and ouv:
            vides.setdefault(el, []).append(ouv)

    produits = []
    exclus = []
    for ident in sorted(m.brut.keys(), key=lambda s: int(s[1:])):
        classe = m.brut[ident][0]
        if classe in _NON_PRODUITS or classe.startswith("IFCREL"):
            continue
        a = None
        corps = m.brut[ident][1]
        # un produit commence par un GlobalId entre apostrophes
        if not corps.startswith(u"('"):
            continue
        a = m.args(ident)
        if len(a) < 7:
            continue
        ref_pl, ref_rep = m._ref(a[5]), m._ref(a[6])
        if not ref_rep or m.classe(ref_rep) != "IFCPRODUCTDEFINITIONSHAPE":
            continue
        if ref_pl and m.classe(ref_pl) != "IFCLOCALPLACEMENT":
            continue
        guid = texte_step(a[0]) or u""
        nom = texte_step(a[2]) or u""
        type_objet = texte_step(a[4]) or texte_step(a[3]) or u""
        if classe in interdit:
            exclus.append((classe, nom, guid))
            continue
        try:
            coques, a_soustraire = m.coques_et_decoupes(ident)
            volumes = preparer(coques)
            decoupes = preparer(a_soustraire)
            ouvertures = []
            for ouv in vides.get(ident, []):
                ouvertures.extend(preparer(m.coques_produit(ouv)))
        except NonSupporte as ex:
            raise NonSupporte(u"{0} '{1}' : geometrie {2}".format(
                classe, nom, ex))
        if not volumes:
            continue
        produits.append({"guid": guid, "classe": classe, "nom": nom,
                         "type": type_objet, "volumes": volumes,
                         "ouvertures": ouvertures, "decoupes": decoupes})
    return {"facteur_metre": m.facteur, "produits": produits, "exclus": exclus}


def allonger(volume, distance):
    """
    Allonge un prisme (trou de boulon) de `distance` metres a chaque bout,
    pour que le percage traverse franchement la piece : un trou dont les
    bouts affleurent les faces de la platine fait echouer l'operation
    booleenne. Les deux bouts sont les deux faces qui ont le plus de sommets.
    Rend le volume inchange si la forme n'est pas un prisme reconnaissable.
    """
    faces = volume["faces"]
    tailles = sorted(set(len(f[0]) for f in faces))
    if len(tailles) < 2:
        return volume
    bouts = [f for f in faces if len(f[0]) == tailles[-1]]
    if len(bouts) != 2:
        return volume
    decalage = {}
    for f in bouts:
        b = f[0]
        n = _norme(_vect((b[1][0] - b[0][0], b[1][1] - b[0][1], b[1][2] - b[0][2]),
                         (b[2][0] - b[0][0], b[2][1] - b[0][1], b[2][2] - b[0][2])))
        if n is None:
            return volume
        for p in b:
            decalage[_cle(p)] = (n[0] * distance, n[1] * distance, n[2] * distance)
    if len(decalage) != 2 * tailles[-1]:
        return volume

    def bouger(p):
        d = decalage.get(_cle(p))
        if d is None:
            return p
        return (p[0] + d[0], p[1] + d[1], p[2] + d[2])

    nouvelles = [[[bouger(p) for p in boucle] for boucle in face]
                 for face in faces]
    return {"faces": nouvelles, "fermee": volume["fermee"],
            "volume": abs(volume_signe(nouvelles))}
