# -*- coding: utf-8 -*-
# =============================================================================
# CONFIG
# =============================================================================
SCRIPT_VERSION = "1.0.4"
SCRIPT_AUTHOR  = "Tony VARIN"
TOOL_NAME      = u"Scinder dalle"
# =============================================================================
# Scinde une ou plusieurs dalles existantes le long de lignes dessinees par
# l'utilisateur (lignes de modele ou de detail, en plan).
#
# Lignes de decoupe acceptees :
#   - une ligne ou une polyligne ouverte (droites et arcs bout a bout) : ses
#     extremites sont prolongees dans leur direction jusqu'au-dela de la dalle,
#     la dalle est coupee en deux de part et d'autre ;
#   - une boucle fermee (rectangle, cercle, polyligne fermee) : la partie
#     interieure devient une dalle a part ;
#   - plusieurs lignes a la fois, y compris en T : une ligne qui s'arrete sur
#     une autre n'est prolongee que dans la partie ou elle est dessinee.
#
# Principe geometrique (sans tessellation des contours) :
#   1. le contour d'esquisse de la dalle est extrude en un solide mince ;
#   2. chaque ligne de decoupe devient une region fermee (la boucle elle-meme,
#      ou un cote de la ligne ouverte ferme par un grand cadre) extrudee ;
#   3. intersection et difference booleennes (BooleanOperationsUtils), puis
#      separation des volumes disjoints (SolidUtils.SplitVolumes) ;
#   4. le contour de chaque morceau est relu sur sa face inferieure : droites
#      et arcs d'origine conserves, segments alignes refusionnes.
#
# Ecriture dans la maquette :
#   - par defaut, toutes les parties sont de nouvelles dalles et l'originale
#     est supprimee (ses elements heberges avec elle) ;
#   - option "Conserver la dalle d'origine" (experimentale, decochee par
#     defaut depuis 1.0.3 : un refus d'esquisse a fait tomber Revit) : la plus
#     grande partie reste l'element d'origine (meme Id, IfcGUID, etiquettes,
#     elements heberges), son esquisse est modifiee via SketchEditScope AVANT
#     toute creation, en recyclant ses lignes pour garder le sens de portee.
#     Si Revit refuse l'esquisse, bascule sur le remplacement complet, signale
#     au bilan avec le texte de l'erreur Revit.
#   Les nouvelles dalles recoivent le type, le niveau, le caractere porteur, le
#   sens de portee de l'originale (Floor.SpanDirectionAngle, relu apres
#   ecriture et signale au bilan s'il n'a pas pu etre reporte), et
#   tous les parametres d'occurrence modifiables de l'originale (decalage,
#   phases, sous-projet, commentaires, #STR_..., marque), sauf l'IfcGUID.
#
# Non gere (refuse avec un message) : dalle inclinee (fleche de pente), dalle
# a forme modifiee (SlabShapeEditor), dalle dans un groupe, lignes non
# horizontales.
# =============================================================================

# Hors filet : strict minimum pour pouvoir afficher une erreur fatale.
import clr
import traceback

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons


def _show_fatal(titre, ex):
    td = TaskDialog(titre)
    td.MainContent = u"Erreur : " + u"{0}".format(ex)
    td.ExpandedContent = traceback.format_exc()
    td.CommonButtons = TaskDialogCommonButtons.Close
    td.Show()


try:
    import io
    import json
    import math
    import os

    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    clr.AddReference("WindowsBase")
    clr.AddReference("System")

    import System
    import System.Windows as SW
    from System.Collections.Generic import List
    from System.Windows import Thickness, Window
    from System.Windows.Controls import (Grid, ScrollBarVisibility,
                                         ScrollViewer, StackPanel)

    from Autodesk.Revit.DB import (Arc, BooleanOperationsType,
                                   BooleanOperationsUtils, BuiltInParameter,
                                   Curve, CurveLoop, DetailCurve, ElementId,
                                   FailureProcessingResult, FailureSeverity,
                                   Floor, GeometryCreationUtilities,
                                   HostObjectUtils, IFailuresPreprocessor,
                                   Line, ModelCurve, PlanarFace,
                                   SketchEditScope, SolidUtils, StorageType,
                                   Transaction, TransactionStatus, Transform,
                                   XYZ)
    from Autodesk.Revit.Exceptions import OperationCanceledException
    from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

    import str_ui

    uidoc = __revit__.ActiveUIDocument
    doc = uidoc.Document
    app = __revit__.Application

    _FOOTER = u"v{0} | STR BIM Tools by Tony Varin".format(SCRIPT_VERSION)

    _PREFS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "prefs.json")

    # Unites internes : pieds.
    PI2_M2 = 0.09290304          # pi2 -> m2
    TOL_NOEUD = 0.005            # ~1.5 mm : extremites considerees jointes
    H_DALLE = 1.0                # epaisseur du solide de travail (pi)
    AIRE_MIN_PI2 = 0.0005 / PI2_M2   # morceau < 5 cm2 : ignore

    # ======================================================================
    # Preferences
    # ======================================================================
    def charger_prefs():
        try:
            if os.path.isfile(_PREFS_FILE):
                with io.open(_PREFS_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def sauver_prefs(prefs):
        try:
            texte = json.dumps(prefs, ensure_ascii=True)
            with io.open(_PREFS_FILE, "w", encoding="utf-8") as f:
                f.write(u"{0}".format(texte))
        except Exception:
            pass

    # ======================================================================
    # Helpers
    # ======================================================================
    def id_value(element_id):
        """Valeur entiere d'un ElementId, sans dependre de IntegerValue."""
        if element_id is None:
            return -1
        try:
            return int(element_id.Value)
        except AttributeError:
            return int(element_id.IntegerValue)

    def nom_dalle(dalle):
        try:
            nom_type = dalle.Name
        except Exception:
            nom_type = u"?"
        return u"{0} [{1}]".format(nom_type, id_value(dalle.Id))

    def fmt_m2(aire_pi2):
        return u"{0:.2f} m²".format(aire_pi2 * PI2_M2)

    class _Avertissements(IFailuresPreprocessor):
        """
        Supprime les avertissements (chevauchement, marque en double...).
        Une erreur bloquante annule tout de suite la transaction
        (ProceedWithRollBack) et son texte est garde dans self.erreurs.
        Renvoyer Continue avec une erreur laisserait Revit la traiter a la fin
        de la commande, document bloque en attendant ("changes to the document
        are temporarily disabled").
        """
        def __init__(self):
            self.erreurs = []

        def PreprocessFailures(self, fa):
            grave = False
            for f in fa.GetFailureMessages():
                if f.GetSeverity() == FailureSeverity.Warning:
                    fa.DeleteWarning(f)
                else:
                    grave = True
                    try:
                        self.erreurs.append(f.GetDescriptionText())
                    except Exception:
                        self.erreurs.append(u"erreur Revit")
            if grave:
                return FailureProcessingResult.ProceedWithRollBack
            return FailureProcessingResult.Continue

    def demarrer(nom, filtre=None):
        t = Transaction(doc, nom)
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(filtre or _Avertissements())
        t.SetFailureHandlingOptions(opts)
        t.Start()
        return t

    def texte_erreur(ex, filtre):
        if filtre is not None and filtre.erreurs:
            return u" ; ".join(filtre.erreurs)
        return u"{0}".format(ex)

    # ======================================================================
    # Selection
    # ======================================================================
    def est_ligne(el):
        return isinstance(el, (ModelCurve, DetailCurve))

    class FiltreDalles(ISelectionFilter):
        def AllowElement(self, el):
            return isinstance(el, Floor)

        def AllowReference(self, ref, pt):
            return False

    class FiltreLignes(ISelectionFilter):
        def AllowElement(self, el):
            return est_ligne(el)

        def AllowReference(self, ref, pt):
            return False

    def selectionner():
        """Retourne (dalles, lignes) ; None si l'utilisateur annule."""
        dalles, lignes = [], []
        for eid in uidoc.Selection.GetElementIds():
            el = doc.GetElement(eid)
            if isinstance(el, Floor):
                dalles.append(el)
            elif est_ligne(el):
                lignes.append(el)
        try:
            if not dalles:
                refs = uidoc.Selection.PickObjects(
                    ObjectType.Element, FiltreDalles(),
                    u"Scinder dalle : sélectionner la ou les dalles, "
                    u"puis Terminer")
                dalles = [doc.GetElement(r) for r in refs]
            if not lignes:
                refs = uidoc.Selection.PickObjects(
                    ObjectType.Element, FiltreLignes(),
                    u"Scinder dalle : sélectionner les lignes de "
                    u"découpe (lignes de modèle ou de détail), "
                    u"puis Terminer")
                lignes = [doc.GetElement(r) for r in refs]
        except OperationCanceledException:
            return None
        return dalles, lignes

    # ======================================================================
    # Geometrie 2D (plan XY)
    # ======================================================================
    def translater_z(courbe, z):
        dz = z - courbe.GetEndPoint(0).Z
        if abs(dz) < 1e-12:
            return courbe
        return courbe.CreateTransformed(
            Transform.CreateTranslation(XYZ(0, 0, dz)))

    def est_horizontale(courbe):
        """Courbe BORNEE (passer d'abord par courbes_bornees : un cercle
        complet est un arc non borne, sans GetEndPoint)."""
        z = courbe.GetEndPoint(0).Z
        for p in courbe.Tessellate():
            if abs(p.Z - z) > 1e-6:
                return False
        return True

    def courbes_bornees(courbe):
        """Decoupe un cercle complet en deux demi-arcs (CurveLoop refuse les
        courbes fermees). Retourne une liste, vide si la courbe est refusee."""
        ferme = (not courbe.IsBound) or (
            courbe.GetEndPoint(0).DistanceTo(courbe.GetEndPoint(1)) < 1e-9)
        if not ferme:
            return [courbe]
        if isinstance(courbe, Arc):
            c, r = courbe.Center, courbe.Radius
            ax, ay = courbe.XDirection, courbe.YDirection
            return [Arc.Create(c, r, 0.0, math.pi, ax, ay),
                    Arc.Create(c, r, math.pi, 2.0 * math.pi, ax, ay)]
        return []

    def refaire(courbe, a, b):
        """Meme courbe, extremites calees exactement sur a et b."""
        if (courbe.GetEndPoint(0).DistanceTo(a) < 1e-9 and
                courbe.GetEndPoint(1).DistanceTo(b) < 1e-9):
            return courbe
        if isinstance(courbe, Line):
            return Line.CreateBound(a, b)
        if isinstance(courbe, Arc):
            return Arc.Create(a, b, courbe.Evaluate(0.5, True))
        return courbe

    def chainer(courbes):
        """
        Assemble des courbes horizontales (meme Z) en chaines bout a bout.
        Retourne une liste de dict {courbes, fermee} ; les courbes de chaque
        chaine sont orientees et jointives.
        """
        noeuds = []

        def noeud(p):
            for i, q in enumerate(noeuds):
                if (abs(p.X - q.X) < TOL_NOEUD and abs(p.Y - q.Y) < TOL_NOEUD
                        and p.DistanceTo(q) < TOL_NOEUD):
                    return i
            noeuds.append(p)
            return len(noeuds) - 1

        aretes = []
        for c in courbes:
            i = noeud(c.GetEndPoint(0))
            j = noeud(c.GetEndPoint(1))
            if i != j:
                aretes.append((i, j, c))
        adj = {}
        for k, (i, j, c) in enumerate(aretes):
            adj.setdefault(i, []).append(k)
            adj.setdefault(j, []).append(k)
        utilisees = set()

        def parcourir(n_depart, k):
            seq = []
            n = n_depart
            while True:
                utilisees.add(k)
                i, j, c = aretes[k]
                if i == n:
                    seq.append(refaire(c, noeuds[i], noeuds[j]))
                    n = j
                else:
                    seq.append(refaire(c.CreateReversed(), noeuds[j],
                                       noeuds[i]))
                    n = i
                if len(adj[n]) != 2:
                    break
                suivantes = [e for e in adj[n] if e not in utilisees]
                if not suivantes:
                    break
                k = suivantes[0]
            return seq, n

        chaines = []
        for n in sorted(adj.keys()):
            if len(adj[n]) == 2:
                continue
            for k in adj[n]:
                if k not in utilisees:
                    seq, fin = parcourir(n, k)
                    chaines.append({"courbes": seq,
                                    "fermee": fin == n and len(seq) > 1})
        for k in range(len(aretes)):
            if k not in utilisees:
                n = aretes[k][0]
                seq, fin = parcourir(n, k)
                chaines.append({"courbes": seq, "fermee": fin == n})
        return chaines

    def polygone(courbes):
        """Points (x, y) d'une boucle tessellee (pour les tests 2D)."""
        pts = []
        for c in courbes:
            tess = list(c.Tessellate())
            for p in tess[:-1]:
                pts.append((p.X, p.Y))
        return pts

    def dans_polygone(x, y, poly):
        dedans = False
        n = len(poly)
        j = n - 1
        for i in range(n):
            xi, yi = poly[i]
            xj, yj = poly[j]
            if (yi > y) != (yj > y):
                if x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                    dedans = not dedans
            j = i
        return dedans

    def dans_contours(x, y, polys):
        """Regle pair-impair sur toutes les boucles (trous compris)."""
        n = 0
        for poly in polys:
            if dans_polygone(x, y, poly):
                n += 1
        return n % 2 == 1

    def _segments_coupent(a, b, c, d):
        def orient(p, q, r):
            v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
            if abs(v) < 1e-12:
                return 0
            return 1 if v > 0 else -1
        return (orient(a, b, c) * orient(a, b, d) < 0 and
                orient(c, d, a) * orient(c, d, b) < 0)

    def polygone_simple(poly):
        n = len(poly)
        for i in range(n):
            a, b = poly[i], poly[(i + 1) % n]
            for j in range(i + 2, n):
                if i == 0 and j == n - 1:
                    continue
                if _segments_coupent(a, b, poly[j], poly[(j + 1) % n]):
                    return False
        return True

    def boucle(courbes):
        cl = CurveLoop()
        for c in courbes:
            cl.Append(c)
        return cl

    def orienter(boucles):
        """Boucles exterieures dans le sens trigonometrique, trous en sens
        horaire (profondeur d'imbrication paire / impaire)."""
        polys = [polygone(list(b)) for b in boucles]
        for i, b in enumerate(boucles):
            x, y = polys[i][0]
            # point legerement a l'interieur du premier segment
            if len(polys[i]) > 1:
                x = (polys[i][0][0] + polys[i][1][0]) / 2.0
                y = (polys[i][0][1] + polys[i][1][1]) / 2.0
            prof = 0
            for j, poly in enumerate(polys):
                if j != i and dans_polygone(x, y, poly):
                    prof += 1
            veut_trigo = (prof % 2 == 0)
            if b.IsCounterclockwise(XYZ.BasisZ) != veut_trigo:
                b.Flip()
        return boucles

    def extrusion(boucles, h):
        lst = List[CurveLoop]()
        for b in boucles:
            lst.Add(b)
        return GeometryCreationUtilities.CreateExtrusionGeometry(
            lst, XYZ.BasisZ, h)

    def volumes(solide):
        """Volumes disjoints d'un solide, sans les eclats."""
        if solide is None or solide.Volume < AIRE_MIN_PI2 * H_DALLE:
            return []
        res = []
        for s in SolidUtils.SplitVolumes(solide):
            if s.Volume >= AIRE_MIN_PI2 * H_DALLE:
                res.append(s)
        return res

    # ======================================================================
    # Lignes de decoupe
    # ======================================================================
    class Decoupe(object):
        """Une chaine de lignes de decoupe, ramenee a Z = 0."""

        def __init__(self, courbes, fermee):
            self.courbes = courbes
            self.fermee = fermee
            self.profondeur = 0
            self.echantillons = []
            for c in courbes:
                for t in (0.1, 0.3, 0.5, 0.7, 0.9):
                    p = c.Evaluate(t, True)
                    self.echantillons.append((p.X, p.Y))

        def touche(self, autre):
            """Une extremite de cette chaine ouverte repose sur l'autre."""
            if self.fermee:
                return False
            for p in (self.courbes[0].GetEndPoint(0),
                      self.courbes[-1].GetEndPoint(1)):
                for c in autre.courbes:
                    if c.Distance(p) < TOL_NOEUD:
                        return True
            return False

        def dans_piece(self, polys):
            for x, y in self.echantillons:
                if dans_contours(x, y, polys):
                    return True
            return False

        def region(self, z, cadre):
            """Boucle fermee a l'altitude z : la boucle elle-meme, ou un cote
            de la ligne ouverte ferme par le cadre (xmin, ymin, xmax, ymax)."""
            courbes = [translater_z(c, z) for c in self.courbes]
            if self.fermee:
                return orienter([boucle(courbes)])[0]
            p0 = courbes[0].GetEndPoint(0)
            pn = courbes[-1].GetEndPoint(1)
            d0 = courbes[0].ComputeDerivatives(0.0, True).BasisX.Negate()
            dn = courbes[-1].ComputeDerivatives(1.0, True).BasisX
            e0, s0 = _sortie_cadre(p0, d0, cadre, z)
            en, sn = _sortie_cadre(pn, dn, cadre, z)
            pts = [en]
            for s_coin, coin in _coins_entre(sn, s0, cadre, z):
                pts.append(coin)
            pts.append(e0)
            region = [Line.CreateBound(e0, p0)] + courbes
            region.append(Line.CreateBound(pn, en))
            for a, b in zip(pts[:-1], pts[1:]):
                if a.DistanceTo(b) > TOL_NOEUD:
                    region.append(Line.CreateBound(a, b))
            if not polygone_simple(polygone(region)):
                raise ValueError(u"la ligne prolongée se recoupe")
            return orienter([boucle(region)])[0]

    def _sortie_cadre(p, d, cadre, z):
        """Point de sortie du rayon (p, d) sur le cadre et son abscisse
        curviligne s dans [0, 4) (0 bas, 1 droite, 2 haut, 3 gauche)."""
        xmin, ymin, xmax, ymax = cadre
        dx, dy = d.X, d.Y
        n = math.sqrt(dx * dx + dy * dy)
        if n < 1e-12:
            raise ValueError(u"direction d'extrémité verticale")
        dx, dy = dx / n, dy / n
        ts = []
        if dx > 1e-12:
            ts.append(((xmax - p.X) / dx, 1))
        elif dx < -1e-12:
            ts.append(((xmin - p.X) / dx, 3))
        if dy > 1e-12:
            ts.append(((ymax - p.Y) / dy, 2))
        elif dy < -1e-12:
            ts.append(((ymin - p.Y) / dy, 0))
        t, cote = min(ts)
        x, y = p.X + t * dx, p.Y + t * dy
        w, h = xmax - xmin, ymax - ymin
        if cote == 0:
            s = (x - xmin) / w
        elif cote == 1:
            s = 1.0 + (y - ymin) / h
        elif cote == 2:
            s = 2.0 + (xmax - x) / w
        else:
            s = 3.0 + (ymax - y) / h
        return XYZ(x, y, z), s

    def _coins_entre(s_de, s_a, cadre, z):
        """Coins du cadre rencontres en parcourant le perimetre de s_de a s_a
        dans le sens trigonometrique."""
        xmin, ymin, xmax, ymax = cadre
        coins = [(1.0, XYZ(xmax, ymin, z)), (2.0, XYZ(xmax, ymax, z)),
                 (3.0, XYZ(xmin, ymax, z)), (4.0, XYZ(xmin, ymin, z))]
        fin = s_a if s_a > s_de else s_a + 4.0
        res = []
        for tour in (0.0, 4.0):
            for s, coin in coins:
                if s_de < s + tour < fin:
                    res.append((s + tour, coin))
        res.sort(key=lambda e: e[0])
        return res

    def preparer_decoupes(lignes):
        """Lignes Revit -> (decoupes ordonnees, messages)."""
        courbes, messages = [], []
        for el in lignes:
            c = el.GeometryCurve
            morceaux = courbes_bornees(c) if c is not None else []
            if not morceaux:
                messages.append(u"Ligne {0} ignorée : courbe fermée "
                                u"non gérée.".format(id_value(el.Id)))
                continue
            if not all(est_horizontale(m) for m in morceaux):
                messages.append(u"Ligne {0} ignorée : pas horizontale."
                                .format(id_value(el.Id)))
                continue
            for m in morceaux:
                courbes.append(translater_z(m, 0.0))
        decoupes = [Decoupe(ch["courbes"], ch["fermee"])
                    for ch in chainer(courbes) if ch["courbes"]]
        # Une ligne qui s'arrete sur une autre (T) passe apres elle, pour
        # n'etre prolongee que dans la partie ou elle est dessinee.
        for _ in range(len(decoupes)):
            for d in decoupes:
                for autre in decoupes:
                    if autre is not d and d.touche(autre):
                        d.profondeur = max(d.profondeur,
                                           autre.profondeur + 1)
        for d in decoupes:
            d.profondeur = min(d.profondeur, len(decoupes))
        decoupes.sort(key=lambda d: d.profondeur)
        return decoupes, messages

    # ======================================================================
    # Analyse d'une dalle
    # ======================================================================
    def controler_dalle(dalle):
        """Message de refus, ou None si la dalle peut etre scindee."""
        if dalle.GroupId != ElementId.InvalidElementId:
            return u"dalle dans un groupe"
        if dalle.SketchId == ElementId.InvalidElementId:
            return u"esquisse introuvable"
        editeur = None
        try:
            editeur = dalle.GetSlabShapeEditor()
        except Exception:
            editeur = getattr(dalle, "SlabShapeEditor", None)
        try:
            if editeur is not None and editeur.IsEnabled:
                return u"forme modifiée (édition de forme active)"
        except Exception:
            pass
        try:
            for ref in HostObjectUtils.GetTopFaces(dalle):
                face = dalle.GetGeometryObjectFromReference(ref)
                if not isinstance(face, PlanarFace) or \
                        abs(face.FaceNormal.Z) < 0.99999:
                    return u"dalle inclinée (flèche de pente)"
        except Exception:
            pass
        return None

    def contour_esquisse(dalle):
        """(z de l'esquisse, boucles orientees du contour)."""
        esquisse = doc.GetElement(dalle.SketchId)
        plan = esquisse.SketchPlane.GetPlane()
        if abs(plan.Normal.Z) < 0.99999:
            raise ValueError(u"esquisse non horizontale")
        z0 = plan.Origin.Z
        courbes = []
        for arr in esquisse.Profile:
            for c in arr:
                for m in courbes_bornees(c):
                    courbes.append(translater_z(m, z0))
        chaines = chainer(courbes)
        if not chaines or any(not ch["fermee"] for ch in chaines):
            raise ValueError(u"contour d'esquisse non fermé")
        return z0, orienter([boucle(ch["courbes"]) for ch in chaines])

    def contour_piece(solide, z0):
        """Boucles de la face inferieure d'un morceau, segments alignes
        refusionnes."""
        boucles = []
        for f in solide.Faces:
            if isinstance(f, PlanarFace) and f.FaceNormal.Z < -0.999 and \
                    abs(f.Origin.Z - z0) < 1e-6:
                for cl in f.GetEdgesAsCurveLoops():
                    boucles.append(simplifier(list(cl)))
        return boucles

    def _alignees(a, b):
        if not (isinstance(a, Line) and isinstance(b, Line)):
            return False
        da, db = a.Direction, b.Direction
        return da.CrossProduct(db).GetLength() < 1e-9 and \
            da.DotProduct(db) > 0

    def simplifier(courbes):
        res = []
        for c in courbes:
            if res and _alignees(res[-1], c):
                res[-1] = Line.CreateBound(res[-1].GetEndPoint(0),
                                           c.GetEndPoint(1))
            else:
                res.append(c)
        if len(res) > 2 and _alignees(res[-1], res[0]):
            res[0] = Line.CreateBound(res[-1].GetEndPoint(0),
                                      res[0].GetEndPoint(1))
            res.pop()
        return res

    def analyser(dalle, decoupes):
        """
        Retourne un dict :
          dalle, nom, erreur (texte ou None), z0,
          pieces : liste de {boucles: [[Curve]], aire: pi2} triee par aire
                   decroissante,
          messages : remarques.
        """
        res = {"dalle": dalle, "nom": nom_dalle(dalle), "erreur": None,
               "pieces": [], "messages": [], "heberges": 0}
        refus = controler_dalle(dalle)
        if refus:
            res["erreur"] = refus
            return res
        try:
            res["heberges"] = len(list(dalle.FindInserts(True, True, True,
                                                         True)))
        except Exception:
            pass
        z0, boucles = contour_esquisse(dalle)
        res["z0"] = z0
        solide = extrusion(boucles, H_DALLE)

        polys = [polygone(list(b)) for b in boucles]
        xs = [p[0] for poly in polys for p in poly]
        ys = [p[1] for poly in polys for p in poly]
        for d in decoupes:
            xs.extend([p[0] for p in d.echantillons])
            ys.extend([p[1] for p in d.echantillons])
            for c in d.courbes:
                for k in (0, 1):
                    xs.append(c.GetEndPoint(k).X)
                    ys.append(c.GetEndPoint(k).Y)
        marge = max(max(xs) - min(xs), max(ys) - min(ys)) + 10.0
        cadre = (min(xs) - marge, min(ys) - marge,
                 max(xs) + marge, max(ys) + marge)

        pieces = [solide]
        for d in decoupes:
            try:
                region = d.region(z0 - 1.0, cadre)
                coupeur = extrusion([region], H_DALLE + 2.0)
            except Exception as ex:
                res["messages"].append(
                    u"Une ligne de découpe est ignorée : {0}."
                    .format(ex))
                continue
            suivantes = []
            for piece in pieces:
                contours = contour_piece(piece, z0)
                if not d.dans_piece([polygone(b) for b in contours]):
                    suivantes.append(piece)
                    continue
                dedans = volumes(BooleanOperationsUtils.ExecuteBooleanOperation(
                    piece, coupeur, BooleanOperationsType.Intersect))
                dehors = volumes(BooleanOperationsUtils.ExecuteBooleanOperation(
                    piece, coupeur, BooleanOperationsType.Difference))
                if dedans and dehors:
                    suivantes.extend(dedans)
                    suivantes.extend(dehors)
                else:
                    suivantes.append(piece)
            pieces = suivantes

        for piece in pieces:
            contours = contour_piece(piece, z0)
            if contours:
                res["pieces"].append({"boucles": contours,
                                      "aire": piece.Volume / H_DALLE})
        res["pieces"].sort(key=lambda p: -p["aire"])
        if len(res["pieces"]) < 2:
            res["erreur"] = u"aucune ligne ne coupe cette dalle"
        return res

    # ======================================================================
    # Ecriture
    # ======================================================================
    _BIP_EXCLUS = set()
    for _nom in ("IFC_GUID", "IFC_TYPE_GUID", "ELEM_TYPE_PARAM",
                 "ELEM_FAMILY_AND_TYPE_PARAM", "ELEM_FAMILY_PARAM",
                 "SYMBOL_ID_PARAM", "LEVEL_PARAM", "SCHEDULE_LEVEL_PARAM",
                 "FLOOR_PARAM_IS_STRUCTURAL"):
        _bip = getattr(BuiltInParameter, _nom, None)
        if _bip is not None:
            _BIP_EXCLUS.add(int(_bip))
    _NOMS_EXCLUS = set([u"ifcguid", u"ifc guid", u"typeifcguid"])

    def _bip_de(param):
        try:
            return param.Definition.BuiltInParameter
        except Exception:
            return BuiltInParameter.INVALID

    def _param_cible(neuve, p):
        if p.IsShared:
            return neuve.get_Parameter(p.GUID)
        bip = _bip_de(p)
        if bip != BuiltInParameter.INVALID:
            return neuve.get_Parameter(bip)
        return neuve.LookupParameter(p.Definition.Name)

    _TYPES_COPIABLES = (StorageType.Double, StorageType.Integer,
                        StorageType.String, StorageType.ElementId)

    def copier_parametres(source, neuve):
        """Copie les parametres d'occurrence modifiables. Retourne le nombre
        de parametres qui n'ont pas pu etre copies."""
        a_copier = []
        for p in source.Parameters:
            if p.IsReadOnly or not p.HasValue or \
                    p.StorageType not in _TYPES_COPIABLES:
                continue
            bip = _bip_de(p)
            if bip != BuiltInParameter.INVALID and int(bip) in _BIP_EXCLUS:
                continue
            if p.Definition.Name.replace(u"_", u" ").lower() in _NOMS_EXCLUS:
                continue
            a_copier.append(p)
        echecs = a_copier
        # Deux passes : un parametre peut dependre d'un autre (phases).
        for _ in range(2):
            restants = []
            for p in echecs:
                cible = _param_cible(neuve, p)
                if cible is None or cible.IsReadOnly:
                    continue
                try:
                    st = p.StorageType
                    if st == StorageType.Double:
                        ok = cible.Set(p.AsDouble())
                    elif st == StorageType.Integer:
                        ok = cible.Set(p.AsInteger())
                    elif st == StorageType.String:
                        ok = cible.Set(p.AsString() or u"")
                    else:
                        ok = cible.Set(p.AsElementId())
                    if ok is False:
                        restants.append(p)
                except Exception:
                    restants.append(p)
            echecs = restants
            if not echecs:
                break
        return len(echecs)

    # Dalles dont le sens de portee n'a pas pu etre reporte (bilan).
    _PORTEE_PERDUE = []

    def angle_portee(dalle):
        """Angle du sens de portee (radians), None si illisible."""
        try:
            return float(dalle.SpanDirectionAngle)
        except Exception:
            return None

    def _meme_angle(a, b):
        """Le symbole de portee est bidirectionnel : egalite modulo pi."""
        d = (a - b) % math.pi
        return d < 1e-6 or math.pi - d < 1e-6

    def reporter_portee(dalle, angle, nom):
        """Remet le sens de portee de l'originale (transaction ouverte).
        Floor.Create l'aligne sinon sur la premiere ligne du contour, et une
        esquisse modifiee peut le deplacer."""
        if angle is None:
            return
        actuel = angle_portee(dalle)
        if actuel is not None and _meme_angle(actuel, angle):
            return
        try:
            dalle.SpanDirectionAngle = angle
            doc.Regenerate()
            actuel = angle_portee(dalle)
            if actuel is not None and _meme_angle(actuel, angle):
                return
        except Exception:
            pass
        _PORTEE_PERDUE.append(nom)

    def creer_dalle(source, boucles, angle=None):
        lst = List[CurveLoop]()
        for b in boucles:
            lst.Add(boucle(b))
        p_porteur = source.get_Parameter(
            BuiltInParameter.FLOOR_PARAM_IS_STRUCTURAL)
        porteur = bool(p_porteur and p_porteur.AsInteger() == 1)
        neuve = Floor.Create(doc, lst, source.GetTypeId(), source.LevelId,
                             porteur, None, 0.0)
        echecs = copier_parametres(source, neuve)
        reporter_portee(neuve, angle, u"{0} (nouvelle partie {1})".format(
            nom_dalle(source), id_value(neuve.Id)))
        return neuve, echecs

    def _meme_courbe(c1, c2):
        """Meme geometrie (sens indifferent) : extremites et milieu."""
        if type(c1) != type(c2) or not c1.IsBound or not c2.IsBound:
            return False
        a0, a1 = c1.GetEndPoint(0), c1.GetEndPoint(1)
        b0, b1 = c2.GetEndPoint(0), c2.GetEndPoint(1)
        if not ((a0.DistanceTo(b0) < 1e-6 and a1.DistanceTo(b1) < 1e-6) or
                (a0.DistanceTo(b1) < 1e-6 and a1.DistanceTo(b0) < 1e-6)):
            return False
        return c1.Evaluate(0.5, True).DistanceTo(
            c2.Evaluate(0.5, True)) < 1e-6

    def _meme_support(c1, c2):
        """Meme droite porteuse (deux droites alignees) ou meme cercle."""
        if isinstance(c1, Line) and isinstance(c2, Line):
            d1 = c1.Direction
            if d1.CrossProduct(c2.Direction).GetLength() > 1e-9:
                return False
            v = c2.GetEndPoint(0) - c1.GetEndPoint(0)
            return v.CrossProduct(d1).GetLength() < 1e-6
        if isinstance(c1, Arc) and isinstance(c2, Arc):
            return (c1.Center.DistanceTo(c2.Center) < 1e-6 and
                    abs(c1.Radius - c2.Radius) < 1e-6)
        return False

    def _parallele(courbe, direction):
        return (direction is not None and isinstance(courbe, Line) and
                courbe.Direction.CrossProduct(direction).GetLength() < 1e-6)

    def reutiliser_lignes(anciennes, nouvelles, angle):
        """
        Fait correspondre les lignes d'esquisse existantes au nouveau contour
        (transaction ouverte, dans le SketchEditScope). Retourne les courbes
        qui restent a creer.

        Revit refuse une esquisse de plancher sans sens de portee ("Le sens
        de portee du plancher n'est pas specifie") : la ligne qui le porte ne
        doit jamais etre supprimee. L'API ne dit pas quelle ligne le porte, on
        supprime donc le moins possible et on RECYCLE les lignes existantes
        (SetGeometryCurve garde l'element et son sens de portee) :
          1. ligne identique                 -> gardee telle quelle ;
          2. meme droite / meme cercle       -> raccourcie ;
          3. ligne parallele a la portee     -> recyclee en priorite ;
          4. autres lignes de meme nature    -> recyclees ;
          5. surplus d'anciennes lignes      -> supprime (les paralleles a la
             portee en dernier) ; manque     -> lignes creees.
        """
        nouvelles = list(nouvelles)
        direction = None
        if angle is not None:
            direction = XYZ(math.cos(angle), math.sin(angle), 0.0)
        restantes = []
        for el in anciennes:
            geo = el.GeometryCurve
            trouve = None
            for c in nouvelles:
                if _meme_courbe(geo, c):
                    trouve = c
                    break
            if trouve is not None:
                nouvelles.remove(trouve)
            else:
                restantes.append(el)

        def recycler(el, c):
            try:
                el.SetGeometryCurve(c, True)
                nouvelles.remove(c)
                return True
            except Exception:
                return False

        libres = []
        for el in restantes:
            geo = el.GeometryCurve
            fait = False
            for c in list(nouvelles):
                if _meme_support(geo, c) and recycler(el, c):
                    fait = True
                    break
            if not fait:
                libres.append(el)

        libres.sort(key=lambda e: 0 if _parallele(e.GeometryCurve,
                                                  direction) else 1)
        a_supprimer = []
        for el in libres:
            geo = el.GeometryCurve
            candidates = [c for c in nouvelles if type(c) == type(geo)]
            candidates.sort(key=lambda c: 0 if _parallele(c, direction)
                            else 1)
            fait = False
            for c in candidates:
                if recycler(el, c):
                    fait = True
                    break
            if not fait:
                a_supprimer.append(el)
        for el in a_supprimer:
            doc.Delete(el.Id)
        return nouvelles

    def remplacer_esquisse(dalle, boucles):
        """
        Remplace le contour de la dalle d'origine (SketchEditScope).
        Les lignes d'esquisse existantes sont gardees ou recyclees (voir
        reutiliser_lignes). Leve une exception avec le texte de l'erreur
        Revit.
        """
        nouvelles = [c for b in boucles for c in b]
        ses = SketchEditScope(doc, u"Scinder dalle - contour")
        try:
            ses.Start(dalle.SketchId)
            esquisse = doc.GetElement(dalle.SketchId)
            filtre = _Avertissements()
            t = demarrer(u"Scinder dalle - contour", filtre)
            try:
                anciennes = []
                for eid in list(esquisse.GetAllElements()):
                    el = doc.GetElement(eid)
                    if isinstance(el, ModelCurve):
                        anciennes.append(el)
                nouvelles = reutiliser_lignes(anciennes, nouvelles,
                                              angle_portee(dalle))
                for c in nouvelles:
                    doc.Create.NewModelCurve(c, esquisse.SketchPlane)
                statut = t.Commit()
            except Exception as ex:
                if t.HasStarted() and not t.HasEnded():
                    t.RollBack()
                raise Exception(texte_erreur(ex, filtre))
            if statut != TransactionStatus.Committed:
                raise Exception(texte_erreur(u"lignes d'esquisse refus\u00e9es",
                                             filtre))
            filtre = _Avertissements()
            try:
                ses.Commit(filtre)
            except Exception as ex:
                raise Exception(texte_erreur(ex, filtre))
            if filtre.erreurs:
                raise Exception(u" ; ".join(filtre.erreurs))
        finally:
            # Pas de Dispose() : appele alors que Revit affiche encore l'erreur
            # d'esquisse, il peut faire tomber Revit.
            try:
                if ses.IsActive:
                    ses.Cancel()
            except Exception:
                pass

    def creer_pieces(dalle, pieces, supprimer_origine, angle):
        """Cree les pieces en nouvelles dalles. Retourne (ids, nb parametres
        non copies) ou leve une exception avec le texte de l'erreur."""
        crees, echecs = [], 0
        filtre = _Avertissements()
        t = demarrer(u"Scinder dalle", filtre)
        try:
            for piece in pieces:
                neuve, n = creer_dalle(dalle, piece["boucles"], angle)
                crees.append(neuve.Id)
                echecs += n
            if supprimer_origine:
                doc.Delete(dalle.Id)
            statut = t.Commit()
        except Exception as ex:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise Exception(texte_erreur(ex, filtre))
        if statut != TransactionStatus.Committed:
            raise Exception(texte_erreur(u"transaction refus\u00e9e par Revit",
                                         filtre))
        return crees, echecs

    # Rempli quand Revit bloque le document (erreur d'esquisse en attente).
    _DOC_BLOQUE = []

    def scinder(analyse, garder_origine):
        """
        Ecrit une dalle analysee. Retourne (ids, nb parametres non copies,
        erreur, remarque).

        Dalle d'origine conservee : son esquisse est modifiee EN PREMIER ; si
        Revit la refuse, rien n'a encore ete cree et on bascule sur le
        remplacement complet (toutes les parties en nouvelles dalles).
        """
        dalle = analyse["dalle"]
        pieces = analyse["pieces"]
        remarque = None
        angle = angle_portee(dalle)
        if garder_origine:
            try:
                remplacer_esquisse(dalle, pieces[0]["boucles"])
                t = demarrer(u"Scinder dalle - sens de port\u00e9e")
                try:
                    reporter_portee(dalle, angle, nom_dalle(dalle))
                    t.Commit()
                except Exception:
                    if t.HasStarted() and not t.HasEnded():
                        t.RollBack()
                    _PORTEE_PERDUE.append(nom_dalle(dalle))
            except Exception as ex:
                remarque = (u"esquisse d'origine refus\u00e9e par Revit ({0}) : "
                            u"dalle remplac\u00e9e par de nouvelles dalles"
                            .format(ex))
                garder_origine = False
        a_creer = pieces[1:] if garder_origine else pieces
        try:
            crees, echecs = creer_pieces(dalle, a_creer, not garder_origine,
                                         angle)
        except Exception as ex:
            if garder_origine:
                return [dalle.Id], 0, (
                    u"contour d'origine r\u00e9duit mais autres parties non "
                    u"cr\u00e9\u00e9es ({0}) : faire Ctrl+Z".format(ex)), None
            texte = u"{0}".format(ex)
            if u"temporarily disabled" in texte or u"read-only" in texte or \
                    u"temporairement" in texte:
                _DOC_BLOQUE.append(True)
                texte = (u"Revit a laiss\u00e9 l'esquisse en erreur. Cliquer "
                         u"\u00ab Quitter l'esquisse \u00bb dans la fen\u00eatre "
                         u"Revit (rien n'est modifi\u00e9), puis relancer "
                         u"l'outil en d\u00e9cochant \u00ab Conserver la dalle "
                         u"d'origine \u00bb")
            return [], 0, texte, remarque
        if garder_origine:
            return [dalle.Id] + crees, echecs, None, remarque
        return crees, echecs, None, remarque

    def supprimer_lignes(lignes):
        t = demarrer(u"Scinder dalle - lignes de découpe")
        try:
            for el in lignes:
                if el.IsValidObject:
                    doc.Delete(el.Id)
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()

    # ======================================================================
    # Fenetre de confirmation
    # ======================================================================
    class DialogueScinder(Window):

        def __init__(self, analyses, messages, prefs):
            self.resultat = None
            self.Title = TOOL_NAME
            self.Width = 560
            self.Height = 520
            self.MinHeight = 360
            self.WindowStartupLocation = \
                SW.WindowStartupLocation.CenterScreen
            self.Background = str_ui.couleur("fond")

            racine = Grid()
            for h in ("Auto", "*", "Auto"):
                racine.RowDefinitions.Add(str_ui.rd(h))
            self.Content = racine

            titre = str_ui.barre_titre(u"Scinder dalle")
            Grid.SetRow(titre, 0)
            racine.Children.Add(titre)

            corps = Grid()
            corps.Margin = Thickness(14, 6, 14, 8)
            for h in ("Auto", "*", "Auto", "Auto"):
                corps.RowDefinitions.Add(str_ui.rd(h))
            Grid.SetRow(corps, 1)
            racine.Children.Add(corps)

            nb_ok = len([a for a in analyses if not a["erreur"]])
            entete = str_ui.section_hdr(
                u"Résultat de l'analyse  ({0} dalle(s) à scinder "
                u"sur {1})".format(nb_ok, len(analyses)))
            Grid.SetRow(entete, 0)
            corps.Children.Add(entete)

            boite = str_ui.group_box(stretch=True)
            defil = ScrollViewer()
            defil.VerticalScrollBarVisibility = ScrollBarVisibility.Auto
            liste = StackPanel()
            defil.Content = liste
            boite.Child = defil
            Grid.SetRow(boite, 1)
            corps.Children.Add(boite)

            for a in analyses:
                if a["erreur"]:
                    liste.Children.Add(str_ui.texte(
                        u"✖  {0} : {1}".format(a["nom"], a["erreur"]),
                        brush=str_ui.couleur("erreur"),
                        marge=Thickness(0, 2, 0, 2)))
                else:
                    aires = u" / ".join(fmt_m2(p["aire"]) for p in a["pieces"])
                    liste.Children.Add(str_ui.texte(
                        u"✔  {0} : {1} parties".format(
                            a["nom"], len(a["pieces"])),
                        gras=True, brush=str_ui.couleur("ok"),
                        marge=Thickness(0, 4, 0, 0)))
                    liste.Children.Add(str_ui.texte(
                        u"      {0}".format(aires),
                        brush=str_ui.couleur("texte_gris")))
                    if a["heberges"]:
                        liste.Children.Add(str_ui.texte(
                            u"      {0} élément(s) hébergé(s) "
                            u"(trémies, familles) : restent sur la dalle "
                            u"d'origine, supprimés si elle est remplacée."
                            .format(a["heberges"]),
                            brush=str_ui.couleur("avertissement")))
                for m in a["messages"]:
                    liste.Children.Add(str_ui.texte(
                        u"      {0}".format(m),
                        brush=str_ui.couleur("avertissement")))
            for m in messages:
                liste.Children.Add(str_ui.texte(
                    u"⚠  {0}".format(m),
                    brush=str_ui.couleur("avertissement"),
                    marge=Thickness(0, 4, 0, 0)))
            for tb in liste.Children:
                tb.TextWrapping = SW.TextWrapping.Wrap

            opt = str_ui.section_hdr(u"Options")
            Grid.SetRow(opt, 2)
            corps.Children.Add(opt)
            gb = str_ui.group_box()
            sp = StackPanel()
            gb.Child = sp
            Grid.SetRow(gb, 3)
            corps.Children.Add(gb)
            self.cb_garder = str_ui.checkbox(
                u"Conserver la dalle d'origine pour la plus grande partie "
                u"(exp\u00e9rimental)",
                coche=prefs.get("garder_origine_v2", False),
                infobulle=u"La plus grande partie garde l'Id, l'IfcGUID, les "
                          u"étiquettes et les éléments "
                          u"hébergés de la dalle d'origine. Sinon, "
                          u"toutes les parties sont de nouvelles dalles et "
                          u"l'originale est supprimée.")
            sp.Children.Add(self.cb_garder)
            self.cb_lignes = str_ui.checkbox(
                u"Supprimer les lignes de découpe après la scission",
                coche=prefs.get("supprimer_lignes", True))
            sp.Children.Add(self.cb_lignes)

            footer, sp_btns, grid_f = str_ui.make_footer(SCRIPT_VERSION)
            Grid.SetRow(footer, 2)
            racine.Children.Add(footer)
            sp_btns.Children.Add(str_ui.footer_btn(
                u"Annuler", "annuler", 90, self._on_annuler))
            b_ok = str_ui.footer_btn(u"Scinder", "appliquer", 110,
                                     self._on_ok)
            b_ok.Margin = Thickness(8, 0, 0, 0)
            b_ok.IsEnabled = nb_ok > 0
            sp_btns.Children.Add(b_ok)
            grid_f.Children.Add(sp_btns)

        def _on_annuler(self, sender, args):
            self.resultat = None
            self.Close()

        def _on_ok(self, sender, args):
            self.resultat = {
                "garder_origine_v2": bool(self.cb_garder.IsChecked),
                "supprimer_lignes": bool(self.cb_lignes.IsChecked),
            }
            self.Close()

    # ======================================================================
    # Bilan
    # ======================================================================
    def afficher(texte_principal, details=None):
        td = TaskDialog(TOOL_NAME)
        td.MainContent = texte_principal
        if details:
            td.ExpandedContent = details
        td.FooterText = u"{0}  -  {1}".format(_FOOTER, SCRIPT_AUTHOR)
        td.CommonButtons = TaskDialogCommonButtons.Close
        td.Show()

    # ======================================================================
    # Main
    # ======================================================================
    def main():
        if doc.IsFamilyDocument:
            afficher(u"Outil prévu pour un projet, pas pour une famille.")
            return
        choix = selectionner()
        if choix is None:
            return
        dalles, lignes = choix
        if not dalles or not lignes:
            afficher(u"Il faut au moins une dalle et une ligne de "
                     u"découpe.")
            return

        decoupes, messages = preparer_decoupes(lignes)
        if not decoupes:
            afficher(u"Aucune ligne de découpe exploitable.",
                     u"\n".join(messages))
            return

        analyses = []
        for dalle in dalles:
            try:
                analyses.append(analyser(dalle, decoupes))
            except Exception as ex:
                analyses.append({"dalle": dalle, "nom": nom_dalle(dalle),
                                 "erreur": u"{0}".format(ex), "pieces": [],
                                 "messages": [], "heberges": 0})

        prefs = charger_prefs()
        dlg = DialogueScinder(analyses, messages, prefs)
        dlg.ShowDialog()
        if dlg.resultat is None:
            return
        prefs.update(dlg.resultat)
        sauver_prefs(prefs)
        garder = dlg.resultat["garder_origine_v2"]

        lignes_bilan, tous_ids, nb_ok, nb_echecs_param = [], [], 0, 0
        nb_remplacees = 0
        for a in analyses:
            if a["erreur"]:
                continue
            if _DOC_BLOQUE:
                lignes_bilan.append(u"\u2716 {0} : non trait\u00e9e (document "
                                    u"bloqu\u00e9 par Revit)".format(a["nom"]))
                continue
            try:
                ids, echecs, erreur, remarque = scinder(a, garder)
            except Exception as ex:
                ids, echecs, erreur, remarque = [], 0, u"{0}".format(ex), None
            if remarque:
                lignes_bilan.append(u"\u26a0 {0} : {1}".format(a["nom"],
                                                                remarque))
                nb_remplacees += 1
            if erreur:
                lignes_bilan.append(u"✖ {0} : {1}".format(a["nom"],
                                                                erreur))
                continue
            nb_ok += 1
            nb_echecs_param += echecs
            tous_ids.extend(ids)
            lignes_bilan.append(u"✔ {0} : {1} parties ({2})".format(
                a["nom"], len(a["pieces"]),
                u", ".join(str(id_value(i)) for i in ids)))

        if nb_ok and dlg.resultat["supprimer_lignes"]:
            supprimer_lignes(lignes)

        if tous_ids:
            sel = List[ElementId]()
            for eid in tous_ids:
                sel.Add(eid)
            uidoc.Selection.SetElementIds(sel)

        texte = u"{0} dalle(s) scindée(s), {1} dalle(s) au total " \
                u"sélectionnée(s).".format(nb_ok, len(tous_ids))
        if nb_remplacees:
            texte += u"\n{0} dalle(s) n'ont pas pu garder leur \u00e9l\u00e9ment " \
                     u"d'origine (voir le d\u00e9tail).".format(nb_remplacees)
        if _PORTEE_PERDUE:
            texte += u"\nSens de port\u00e9e non report\u00e9 sur {0} dalle(s) : " \
                     u"\u00e0 v\u00e9rifier (voir le d\u00e9tail).".format(
                         len(_PORTEE_PERDUE))
            lignes_bilan.append(u"Sens de port\u00e9e \u00e0 v\u00e9rifier :")
            lignes_bilan.extend(u"  - " + n for n in _PORTEE_PERDUE)
        if nb_echecs_param:
            texte += u"\n{0} paramètre(s) n'ont pas pu être " \
                     u"recopié(s) : à contrôler.".format(
                         nb_echecs_param)
        texte += u"\nContrôler les jonctions avec les murs et les " \
                 u"poutres, et l'armature éventuelle."
        afficher(texte, u"\n".join(lignes_bilan))

    main()

except Exception as _ex:
    _show_fatal(u"{0} v{1} - Erreur".format(TOOL_NAME, SCRIPT_VERSION), _ex)
