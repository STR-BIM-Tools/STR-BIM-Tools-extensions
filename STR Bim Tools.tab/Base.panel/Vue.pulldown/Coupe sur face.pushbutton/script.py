# -*- coding: utf-8 -*-
# =============================================================================
# CONFIG
# =============================================================================
SCRIPT_VERSION = "1.7.0"
SCRIPT_AUTHOR  = "Tony VARIN"
TOOL_NAME      = "Coupe sur face"
# =============================================================================
# Cree une vue de coupe Revit (ViewSection) face a la face cliquee d'un objet,
# du modele courant ou d'une maquette liee.
#
# Workflow :
#   0. Barre de reglage posee sur la barre des options de Revit ; elle
#      reste affichee pendant le clic et se ferme apres. Deplacable par sa
#      poignee bleue "STR", position memorisee.
#   1. Clic sur la face d'un objet (vue en plan, coupe, elevation ou 3D)
#   2. La face est retrouvee dans la geometrie de l'element ; sa normale au
#      point cliquee donne le sens de regard (on regarde la face de face)
#   3. La coupe est creee :
#        - plan de coupe   : 5 cm devant la face, cote exterieur
#        - fond de vue     : 5 cm au-dela du point le plus profond de l'objet
#        - cadrage         : contour de la face projete + 50 cm de chaque cote
#        (les trois distances sont reglables dans une "fausse barre des
#         options" posee sur celle de Revit pendant le clic, preremplie avec
#         les dernieres valeurs, memorisees dans prefs.json a cote du script)
#        - echelle         : celle de la vue dans laquelle on a clique
#        - orientation     : face verticale ou inclinee -> Z en haut ;
#                            face horizontale (dessus / dessous de dalle)
#                            -> coupe alignee sur le grand cote de la face
#   4. Nommage STR_Coupe_Face_XXX (XXX = 001, 002, ...) puis ouverture.
#
# Deux gabarits de vue au choix dans la barre (tous les gabarits du projet,
# derniers choix memorises par leur nom) :
#   - "1er gabarit"    : applique UNE FOIS (proprietes copiees, comme
#                        "Appliquer les proprietes du gabarit"), puis
#                        detache ; typiquement un gabarit de filtres ;
#   - "Gabarit final"  : associe a la vue et conserve pour le rendu.
# Le gabarit final doit laisser les filtres non pilotes, sinon il ecrase
# ceux du 1er gabarit : l'outil le signale. "(aucun)" en gabarit final
# retire aussi le gabarit que le type de coupe poserait d'office. Si le
# gabarit final pilote l'echelle, c'est lui qui gagne (signale aussi).
#
# Valeurs par defaut (si prefs.json absent ou illisible) :
#   offset_face_cm     5 cm  retrait du plan de coupe devant la face
#   au_dela_objet_cm   5 cm  fond de vue au-dela de l'objet
#   marge_cadre_cm    50 cm  marge autour du contour de la face
#   SECTION_TYPE_NAMES      types de coupe recherches, dans l'ordre
# =============================================================================

# Hors filet — strict minimum pour pouvoir afficher une erreur fatale
import clr, traceback
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons


def _show_fatal(title, ex):
    td = TaskDialog(title)
    td.MainContent     = u"Erreur : " + str(ex)
    td.ExpandedContent = traceback.format_exc()
    td.CommonButtons   = TaskDialogCommonButtons.Close
    td.Show()


try:
    import re
    import math
    import os
    import io
    import json

    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    clr.AddReference("WindowsBase")
    import System.Windows as SW
    from System.Windows import Thickness
    from System.Windows.Controls import StackPanel, Border, Orientation, \
        TextBlock
    from System.Windows.Input import Cursors, MouseButton
    from System.Windows.Interop import WindowInteropHelper

    import str_ui

    from Autodesk.Revit.DB import (
        FilteredElementCollector, Transaction, TransactionStatus,
        XYZ, Transform, BoundingBoxXYZ, Options, ViewDetailLevel,
        Solid, GeometryInstance, Face, Mesh, View3D,
        ViewFamilyType, ViewFamily, ViewSection, View, ViewType,
        ElementTypeGroup, RevitLinkInstance, Element,
        BuiltInParameter, ElementId
    )
    from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
    from Autodesk.Revit.Exceptions import OperationCanceledException

    # -----------------------------------------------------------------------
    # Contexte Revit
    # -----------------------------------------------------------------------
    uidoc       = __revit__.ActiveUIDocument
    doc         = uidoc.Document
    active_view = uidoc.ActiveView

    _FOOTER = u"v{} | STR BIM Tools by Tony Varin".format(SCRIPT_VERSION)

    # -----------------------------------------------------------------------
    # Constantes geometriques (pieds — 1 m = 3.28084 ft)
    # -----------------------------------------------------------------------
    M2FT            = 3.28084

    # Distances reglables dans le bandeau de lancement, en cm dans
    # prefs.json (par poste, ignore par git).
    _PREFS_FILE = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "prefs.json")
    # (cle, libelle, infobulle, defaut en cm)
    CHAMPS = [
        ("offset_face_cm",
         u"Distance depuis la face",
         u"Retrait du plan de coupe devant la face cliquée (côté extérieur).",
         5.0),
        ("au_dela_objet_cm",
         u"Distance au-delà de l'objet",
         u"Fond de vue : distance au-delà du point le plus profond de "
         u"l'objet, derrière la face.",
         5.0),
        ("marge_cadre_cm",
         u"Distance au-delà du périmètre de la face",
         u"Marge du cadrage autour du contour de la face, de chaque côté.",
         50.0),
    ]
    MAX_CM = 1000.0

    def load_prefs():
        try:
            with io.open(_PREFS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_prefs(data):
        try:
            txt = json.dumps(data, ensure_ascii=False, indent=2)
            if isinstance(txt, bytes):        # IronPython 2.7 : json rend un str
                txt = txt.decode("utf-8")
            with io.open(_PREFS_FILE, "w", encoding="utf-8") as f:
                f.write(txt)
        except Exception:
            pass

    def lire_cm(texte):
        """'5', '5,5' ou '5.5' -> float ; None si invalide ou hors bornes."""
        try:
            v = float(texte.strip().replace(u",", u"."))
        except Exception:
            return None
        if v < 0.0 or v > MAX_CM:
            return None
        return v

    def fmt_cm(v):
        return (u"{:g}".format(v)).replace(u".", u",")

    # =======================================================================
    # FAUSSE BARRE DES OPTIONS
    # =======================================================================
    # L'API Revit ne donne pas acces a la vraie barre des options : on pose
    # par-dessus une fenetre WPF sans bordure, non modale, qui ne prend pas
    # le focus (Revit garde la main pour le clic sur la face). Ancrage :
    # bord gauche de la fenetre Revit, bas = haut de la zone de dessin
    # (UIApplication.MainWindowExtents / DrawingAreaExtents, en pixels).
    # Si l'utilisateur la deplace, le decalage est memorise.

    HAUTEUR_BARRE = 28          # DIP, proche de la barre des options native

    def echelle_dpi():
        """Pixels par DIP de l'ecran principal (1.0 a 100 %, 1.25 a 125 %)."""
        try:
            clr.AddReference("System.Windows.Forms")
            from System.Windows.Forms import Screen
            px = float(Screen.PrimaryScreen.Bounds.Height)
            dip = float(SW.SystemParameters.PrimaryScreenHeight)
            if px > 0 and dip > 0:
                return px / dip
        except Exception:
            pass
        return 1.0

    def ancre_barre():
        """(x, y) en DIP : bord gauche Revit, haut de la zone de dessin."""
        try:
            k = echelle_dpi()
            app_ui = __revit__
            fen = app_ui.MainWindowExtents
            zone = app_ui.DrawingAreaExtents
            return fen.Left / k, zone.Top / k
        except Exception:
            return None

    SANS_GABARIT = u"(aucun)"

    def gabarits_vue(document):
        """
        [(nom, ElementId)] de tous les gabarits de vue du projet, tries.
        Un gabarit d'un autre type de vue (plan, 3D...) peut etre refuse par
        Revit pour une coupe : c'est controle a l'application.
        """
        out = []
        for v in FilteredElementCollector(document).OfClass(View):
            try:
                if v.IsTemplate:
                    out.append((v.Name, v.Id))
            except Exception:
                pass
        out.sort(key=lambda x: x[0].lower())
        return out

    def pilote_filtres(gabarit):
        """True si le gabarit pilote les filtres (case cochee dans Revit)."""
        try:
            fid = ElementId(BuiltInParameter.VIS_GRAPHICS_FILTERS)
            libres = gabarit.GetNonControlledTemplateParameterIds()
            return not any(i.IntegerValue == fid.IntegerValue for i in libres)
        except Exception:
            return False

    class BarreOptions(object):
        def __init__(self, prefs):
            self.prefs = prefs
            self.zones = {}
            self.ancre = ancre_barre()

            win = SW.Window()
            win.Title = TOOL_NAME
            win.WindowStyle = getattr(SW.WindowStyle, "None")   # mot reserve en Py3
            win.ResizeMode = SW.ResizeMode.NoResize
            win.ShowInTaskbar = False
            win.ShowActivated = False
            win.SizeToContent = SW.SizeToContent.Width
            win.Height = HAUTEUR_BARRE
            win.Background = str_ui.hex_brush("#F0F0F0")
            win.BorderBrush = str_ui.couleur("bordure")
            win.BorderThickness = Thickness(0, 0, 1, 1)
            self.win = win

            sp = StackPanel()
            sp.Orientation = Orientation.Horizontal

            # Poignee : deplace la barre (glisser)
            poignee = Border()
            poignee.Background = str_ui.couleur("titre")
            poignee.Padding = Thickness(8, 0, 8, 0)
            poignee.Cursor = Cursors.SizeAll
            poignee.ToolTip = u"Glisser pour déplacer la barre (position mémorisée)"
            lbl = TextBlock()
            lbl.Text = u"STR"
            lbl.FontWeight = SW.FontWeights.Bold
            lbl.FontSize = 11
            lbl.Foreground = str_ui.hex_brush("#FFFFFF")
            lbl.VerticalAlignment = SW.VerticalAlignment.Center
            poignee.Child = lbl
            poignee.MouseLeftButtonDown += self._glisser
            sp.Children.Add(poignee)

            sp.Children.Add(str_ui.texte(
                u"Coupe sur face :", gras=True, brush=str_ui.couleur("titre"),
                marge=Thickness(8, 0, 10, 0)))

            libelles_courts = {
                "offset_face_cm":   u"Depuis la face",
                "au_dela_objet_cm": u"Au-delà de l'objet",
                "marge_cadre_cm":   u"Au-delà du périmètre",
            }
            for cle, libelle, infobulle, defaut in CHAMPS:
                v = prefs.get(cle, defaut)
                try:
                    v = float(v)
                    if not (0.0 <= v <= MAX_CM):
                        v = defaut
                except Exception:
                    v = defaut
                t = str_ui.texte(libelles_courts[cle] + u" :",
                                 marge=Thickness(0, 0, 4, 0))
                t.ToolTip = libelle + u"\n" + infobulle
                sp.Children.Add(t)
                z = str_ui.zone_texte(46, fmt_cm(v))
                z.Height = 20
                z.Padding = Thickness(2, 0, 2, 0)
                z.VerticalAlignment = SW.VerticalAlignment.Center
                z.ToolTip = libelle + u"\n" + infobulle
                sp.Children.Add(z)
                sp.Children.Add(str_ui.texte(u"cm", marge=Thickness(3, 0, 12, 0)))
                self.zones[cle] = z

            # Gabarits de vue : 1er (applique une fois) puis final (associe)
            items = [(SANS_GABARIT, None)] + gabarits_vue(doc)
            self.cb_premier = self._combo_gabarit(
                sp, items, u"1er gabarit :", "gabarit_premier",
                u"Appliqué une seule fois à la création (propriétés copiées "
                u"dans la vue, sans rester associé).\n"
                u"Typiquement un gabarit qui ne contient que les filtres.")
            self.cb_gabarit = self._combo_gabarit(
                sp, items, u"Gabarit final :", "gabarit",
                u"Associé à la vue et conservé pour le rendu final.\n"
                u"Il doit laisser les filtres non pilotés pour garder ceux "
                u"du 1er gabarit.\n"
                u"(aucun) : pas de gabarit associé, l'échelle de la vue "
                u"active est conservée.")

            b = str_ui.small_btn(u"Défauts", self._defauts,
                                 u"Remettre 5 / 5 / 50 cm")
            b.Height = 20
            b.VerticalAlignment = SW.VerticalAlignment.Center
            sp.Children.Add(b)

            sp.Children.Add(str_ui.texte(
                u"Cliquez la face (Échap : annuler)",
                brush=str_ui.couleur("texte_gris"),
                marge=Thickness(6, 0, 14, 0)))
            sp.Children.Add(str_ui.texte(
                _FOOTER, taille=9, brush=str_ui.couleur("texte_footer"),
                marge=Thickness(0, 0, 8, 0)))

            win.Content = sp

            try:
                WindowInteropHelper(win).Owner = __revit__.MainWindowHandle
            except Exception:
                win.Topmost = True

            self._placer()

        def _placer(self):
            win = self.win
            win.WindowStartupLocation = SW.WindowStartupLocation.Manual
            if self.ancre is None:
                win.Left = 200
                win.Top = 120
                return
            ax, ay = self.ancre
            try:
                dx = float(self.prefs.get("barre_dx", 4.0))
                dy = float(self.prefs.get("barre_dy", -HAUTEUR_BARRE))
            except Exception:
                dx, dy = 4.0, -float(HAUTEUR_BARRE)
            win.Left = ax + dx
            win.Top = ay + dy

        def _glisser(self, s, e):
            try:
                if e.ChangedButton == MouseButton.Left:
                    self.win.DragMove()
            except Exception:
                pass

        def _defauts(self, s, e):
            for cle, _l, _i, defaut in CHAMPS:
                self.zones[cle].Text = fmt_cm(defaut)

        def afficher(self):
            self.win.Show()

        def fermer(self):
            try:
                self.win.Close()
            except Exception:
                pass

        def position(self):
            """Decalage courant par rapport a l'ancre, pour prefs.json."""
            if self.ancre is None:
                return {}
            return {"barre_dx": self.win.Left - self.ancre[0],
                    "barre_dy": self.win.Top - self.ancre[1]}

        def lire(self):
            """
            Retourne ({cle: cm}, None) ou (None, message d'erreur).
            """
            valeurs = {}
            for cle, libelle, _i, _d in CHAMPS:
                v = lire_cm(self.zones[cle].Text)
                if v is None:
                    return None, (
                        u"{} : valeur invalide ('{}').\nEntrez un nombre "
                        u"entre 0 et {:g} cm.".format(
                            libelle, self.zones[cle].Text, MAX_CM))
                valeurs[cle] = v
            return valeurs, None

        def _combo_gabarit(self, sp, items, libelle, cle_pref, infobulle):
            t = str_ui.texte(libelle, marge=Thickness(0, 0, 4, 0))
            t.ToolTip = infobulle
            sp.Children.Add(t)
            cb = str_ui.combo(items, 0, 180, infobulle)
            cb.Height = 20
            cb.VerticalAlignment = SW.VerticalAlignment.Center
            dernier = self.prefs.get(cle_pref, SANS_GABARIT)
            for i in range(cb.Items.Count):
                if cb.Items[i].Content == dernier:
                    cb.SelectedIndex = i
                    break
            cb.Margin = Thickness(0, 0, 12, 0)
            sp.Children.Add(cb)
            return cb

        @staticmethod
        def _choix(cb):
            it = cb.SelectedItem
            if it is None:
                return SANS_GABARIT, None
            return it.Content, it.Tag

        def gabarits(self):
            """((nom, id) du 1er gabarit, (nom, id) du gabarit final)."""
            return self._choix(self.cb_premier), self._choix(self.cb_gabarit)

    # Valeurs par defaut ; remplacees dans main() par celles du bandeau
    OFFSET_FACE_FT  = 0.05 * M2FT
    DEPTH_BEYOND_FT = 0.05 * M2FT
    MARGE_CADRE_FT  = 0.50 * M2FT
    REGLAGES_CM     = dict((c[0], c[3]) for c in CHAMPS)

    TOL_FACE_FT     = 0.01 * M2FT   # 1 cm : faces a egalite sous le clic
    LIMITE_HORIZ    = 0.95          # |n.Z| au-dela : face consideree horizontale

    SECTION_TYPE_NAMES = (u"STR_Coupe", u"ABI_Coupe")
    VIEW_NAME_PREFIX   = u"STR_Coupe_Face_"

    # =======================================================================
    # HELPERS GENERIQUES
    # =======================================================================

    def ft_to_cm(v):
        return v / M2FT * 100.0

    def elem_name(e):
        """Nom robuste (ViewFamilyType & co : .Name ambigu sous IronPython)."""
        if e is None:
            return u""
        try:
            return Element.Name.GetValue(e)
        except Exception:
            pass
        try:
            return e.Name
        except Exception:
            return u"?"

    def dot(a, b):
        return a.X * b.X + a.Y * b.Y + a.Z * b.Z

    def message(texte, titre=None):
        td = TaskDialog(titre or TOOL_NAME)
        td.MainContent = texte
        td.FooterText  = _FOOTER
        td.Show()

    # =======================================================================
    # SELECTION
    # =======================================================================

    class FiltreObjets(ISelectionFilter):
        """Tout element porteur de geometrie, liens compris."""
        def AllowElement(self, elem):
            try:
                if isinstance(elem, View):
                    return False
                return elem.Category is not None
            except Exception:
                return False

        def AllowReference(self, ref, point):
            return True

    # =======================================================================
    # GEOMETRIE
    # =======================================================================

    # Les objets acier des assemblages (platines, boulons...) ne livrent pas
    # tous leur geometrie avec la lecture par defaut : on essaie plusieurs
    # modes, comme "Quantification Platines".
    STRATEGIES = (
        (0, u"modele, objets visibles"),
        (1, u"vue active"),
        (2, u"vue 3D du projet"),
        (3, u"modele, objets non visibles inclus"),
    )

    def find_view3d():
        try:
            for v in FilteredElementCollector(doc).OfClass(View3D):
                if not v.IsTemplate:
                    return v
        except Exception:
            pass
        return None

    def geometry_options(strategie, dans_lien):
        opt = Options()
        opt.ComputeReferences = True
        if strategie in (1, 2):
            # Une vue de l'hote ne sert pas a lire un element d'un lien
            if dans_lien:
                return None
            vue = active_view if strategie == 1 else find_view3d()
            if vue is None:
                return None
            try:
                opt.View = vue
            except Exception:
                return None
            return opt
        opt.IncludeNonVisibleObjects = (strategie == 3)
        opt.DetailLevel = ViewDetailLevel.Fine
        return opt

    def collect_geometry(geom, solids, meshes, depth=0):
        """Solides (meme ouverts) et maillages, instances developpees."""
        if geom is None or depth > 5:
            return
        for g in geom:
            try:
                if isinstance(g, Solid):
                    if g.Faces.Size > 0:
                        solids.append(g)
                elif isinstance(g, Mesh):
                    if g.NumTriangles > 0:
                        meshes.append(g)
                elif isinstance(g, GeometryInstance):
                    collect_geometry(g.GetInstanceGeometry(), solids, meshes,
                                     depth + 1)
            except Exception:
                pass

    def geometry_of(elem, dans_lien):
        """
        Retourne (solides, maillages, libelle_strategie, essais).
        essais : compte rendu de chaque mode, pour le message d'echec.
        """
        essais = []
        for strat, libelle in STRATEGIES:
            opt = geometry_options(strat, dans_lien)
            if opt is None:
                essais.append(u"{} : indisponible".format(libelle))
                continue
            solids, meshes = [], []
            try:
                collect_geometry(elem.get_Geometry(opt), solids, meshes)
            except Exception as ex:
                essais.append(u"{} : erreur {}".format(libelle, ex))
                continue
            essais.append(u"{} : {} solide(s), {} maillage(s)".format(
                libelle, len(solids), len(meshes)))
            if solids or meshes:
                return solids, meshes, libelle, essais
        return [], [], None, essais

    def face_at_point(solids, pt, regard):
        """
        Face la plus proche de pt (coordonnees du document de l'element).
        Sur une arete, plusieurs faces sont a distance nulle : on garde celle
        qui est la plus tournee vers l'observateur (regard = ViewDirection de
        la vue active, exprimee dans le meme repere).
        Retourne (face, uv) ou (None, None).
        """
        candidats = []
        for s in solids:
            for f in s.Faces:
                try:
                    res = f.Project(pt)
                except Exception:
                    res = None
                if res is None:
                    continue
                candidats.append((res.Distance, f, res.UVPoint))
        if not candidats:
            return None, None
        d_min = min(c[0] for c in candidats)
        egaux = [c for c in candidats if c[0] <= d_min + TOL_FACE_FT]
        meilleur, score_max = None, None
        for d, f, uv in egaux:
            try:
                score = dot(f.ComputeNormal(uv), regard)
            except Exception:
                score = -2.0
            if score_max is None or score > score_max:
                meilleur, score_max = (f, uv), score
        return meilleur

    def mesh_face_at_point(meshes, pt, regard):
        """
        Repli pour une geometrie en maillage : triangle sous le clic, puis
        tous les triangles coplanaires du meme maillage (= la "face").
        La normale est orientee vers l'observateur (on a clique une face vue).
        Retourne (normale, point, sommets_face, sommets_maillage) ou None.
        """
        meilleur = None
        for m in meshes:
            for i in range(m.NumTriangles):
                tri = m.get_Triangle(i)
                a, b, c = tri.get_Vertex(0), tri.get_Vertex(1), tri.get_Vertex(2)
                n = (b - a).CrossProduct(c - a)
                if n.GetLength() < 1e-12:
                    continue
                n = n.Normalize()
                d = abs(dot(pt - a, n))
                # Point dans le triangle (test des trois cotes, tolerant)
                proj = pt - n.Multiply(dot(pt - a, n))
                dedans = True
                for p0, p1 in ((a, b), (b, c), (c, a)):
                    if dot((p1 - p0).CrossProduct(proj - p0), n) < -1e-4:
                        dedans = False
                        break
                if not dedans:
                    d += 1.0          # penalite : hors du triangle
                if meilleur is None or d < meilleur[0]:
                    meilleur = (d, m, n, a)
        if meilleur is None or meilleur[0] > TOL_FACE_FT:
            return None
        _, m, n, a = meilleur
        if dot(n, regard) < 0.0:
            n = n.Negate()
        sommets_face = []
        for i in range(m.NumTriangles):
            tri = m.get_Triangle(i)
            pts = [tri.get_Vertex(k) for k in range(3)]
            nt = (pts[1] - pts[0]).CrossProduct(pts[2] - pts[0])
            if nt.GetLength() < 1e-12:
                continue
            nt = nt.Normalize()
            if abs(dot(nt, n)) < 0.9998:                 # ~1 degre
                continue
            if any(abs(dot(p - a, n)) > 0.001 * M2FT for p in pts):
                continue
            sommets_face.extend(pts)
        tous = [m.Vertices[k] for k in range(m.Vertices.Count)]
        return n, pt - n.Multiply(dot(pt - a, n)), sommets_face, tous

    def face_points(face):
        """Sommets du maillage de la face (gere les faces courbes)."""
        pts = []
        try:
            mesh = face.Triangulate()
            for i in range(mesh.Vertices.Count):
                pts.append(mesh.Vertices[i])
        except Exception:
            pass
        if not pts:
            try:
                for loop in face.EdgeLoops:
                    for edge in loop:
                        pts.extend(list(edge.Tessellate()))
            except Exception:
                pass
        return pts

    def solid_points(solids):
        """Points d'aretes discretisees de tous les solides de l'element."""
        pts = []
        for s in solids:
            try:
                for edge in s.Edges:
                    pts.extend(list(edge.Tessellate()))
            except Exception:
                pass
        return pts

    def project_on_plane(v, n):
        """Composante de v perpendiculaire a n (n unitaire)."""
        k = dot(v, n)
        return XYZ(v.X - n.X * k, v.Y - n.Y * k, v.Z - n.Z * k)

    def convex_hull(pts2d):
        """Enveloppe convexe 2D (chaine monotone), sens trigonometrique."""
        pts = sorted(set((round(x, 6), round(y, 6)) for x, y in pts2d))
        if len(pts) < 3:
            return pts

        def cross(o, a, b):
            return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

        bas, haut = [], []
        for p in pts:
            while len(bas) >= 2 and cross(bas[-2], bas[-1], p) <= 0:
                bas.pop()
            bas.append(p)
        for p in reversed(pts):
            while len(haut) >= 2 and cross(haut[-2], haut[-1], p) <= 0:
                haut.pop()
            haut.append(p)
        return bas[:-1] + haut[:-1]

    def face_axis(points, normal, u, v):
        """
        Direction du plus grand cote du rectangle d'aire minimale qui
        enveloppe la face (repere de travail u, v dans le plan de la face).
        C'est l'axe "naturel" de l'objet : platine, poutre, dalle en biais.
        Retourne un vecteur unitaire du plan, ou None.
        """
        p2 = [(dot(p, u), dot(p, v)) for p in points]
        hull = convex_hull(p2)
        if len(hull) < 3:
            return None
        meilleur = None
        for i in range(len(hull)):
            a, b = hull[i], hull[(i + 1) % len(hull)]
            dx, dy = b[0] - a[0], b[1] - a[1]
            lg = math.hypot(dx, dy)
            if lg < 1e-9:
                continue
            ex, ey = dx / lg, dy / lg            # axe le long du cote
            le = [x * ex + y * ey for x, y in hull]
            lt = [-x * ey + y * ex for x, y in hull]
            L, H = max(le) - min(le), max(lt) - min(lt)
            aire = L * H
            if meilleur is None or aire < meilleur[0] - 1e-9:
                # axe = plus grand cote du rectangle
                if L >= H:
                    meilleur = (aire, ex, ey)
                else:
                    meilleur = (aire, -ey, ex)
        if meilleur is None:
            return None
        _, ex, ey = meilleur
        axe = u.Multiply(ex) + v.Multiply(ey)
        return axe.Normalize()

    def view_frame(normal, points):
        """
        Repere de la coupe pour une face de normale exterieure 'normal'.
        Retourne (droite, haut) unitaires ; l'observateur est du cote de
        la normale et regarde la face.
        - face verticale ou inclinee : Z en haut ;
        - face horizontale : "droite" suit le plus grand cote de la face
          (coupe alignee sur l'objet), le sens est choisi pour rester au
          plus pres du haut de la vue active.
        """
        if abs(normal.Z) < LIMITE_HORIZ:
            haut = project_on_plane(XYZ.BasisZ, normal).Normalize()
            return haut.CrossProduct(normal).Normalize(), haut

        ref_haut = None
        for cand in (active_view.UpDirection, XYZ.BasisY, XYZ.BasisX):
            try:
                h = project_on_plane(cand, normal)
                if h.GetLength() > 1e-3:
                    ref_haut = h.Normalize()
                    break
            except Exception:
                pass
        ref_droite = ref_haut.CrossProduct(normal).Normalize()

        axe = None
        try:
            axe = face_axis(points, normal, ref_droite, ref_haut)
        except Exception:
            axe = None
        if axe is None:
            return ref_droite, ref_haut

        # Parmi les 4 orientations alignees sur l'axe (droite = +-axe ou
        # +-perpendiculaire), garder le grand cote horizontal a l'ecran et
        # le haut le plus proche du haut de reference.
        droite = axe
        haut = normal.CrossProduct(droite).Normalize()
        if dot(haut, ref_haut) < 0.0:
            droite = droite.Negate()
            haut = haut.Negate()
        return droite, haut

    # =======================================================================
    # VUES
    # =======================================================================

    def get_section_type(document):
        par_nom = {}
        premier = None
        for vft in FilteredElementCollector(document).OfClass(ViewFamilyType):
            try:
                if vft.ViewFamily != ViewFamily.Section:
                    continue
            except Exception:
                continue
            if premier is None:
                premier = vft
            par_nom[elem_name(vft)] = vft
        for nom in SECTION_TYPE_NAMES:
            if nom in par_nom:
                return par_nom[nom]
        try:
            tid = document.GetDefaultElementTypeId(
                ElementTypeGroup.ViewTypeSection)
            if tid != ElementId.InvalidElementId:
                return document.GetElement(tid)
        except Exception:
            pass
        return premier

    def next_view_name(document):
        motif = re.compile(u"^" + re.escape(VIEW_NAME_PREFIX) + u"(\\d+)$")
        idx_max = 0
        for v in FilteredElementCollector(document).OfClass(View):
            try:
                m = motif.match(v.Name)
                if m:
                    idx_max = max(idx_max, int(m.group(1)))
            except Exception:
                pass
        return u"{}{:03d}".format(VIEW_NAME_PREFIX, idx_max + 1)

    def build_box(origin, droite, haut, normal, x0, x1, y0, y1, profondeur,
                  inverse):
        """
        BoundingBoxXYZ pour ViewSection.CreateSection.
        Convention attendue (inverse=False) : repere direct, BasisZ vers
        l'observateur, plan de coupe en Max.Z = 0, fond en Min.Z.
        inverse=True : convention opposee, essayee seulement si Revit a
        cree la vue dans l'autre sens (voir controle apres creation).
        """
        t = Transform.CreateTranslation(XYZ.Zero)
        t.Origin = origin
        if not inverse:
            t.BasisX, t.BasisY, t.BasisZ = droite, haut, normal
            z_min, z_max = -profondeur, 0.0
        else:
            t.BasisX = droite.Negate()
            t.BasisY = haut
            t.BasisZ = normal.Negate()
            x0, x1 = -x1, -x0
            z_min, z_max = 0.0, profondeur
        box = BoundingBoxXYZ()
        box.Transform = t
        box.Min = XYZ(x0, y0, z_min)
        box.Max = XYZ(x1, y1, z_max)
        return box

    # =======================================================================
    # MAIN
    # =======================================================================

    def main():
        if active_view.ViewType not in (
                ViewType.FloorPlan, ViewType.CeilingPlan,
                ViewType.EngineeringPlan, ViewType.AreaPlan,
                ViewType.Section, ViewType.Elevation, ViewType.Detail,
                ViewType.ThreeD):
            message(u"Lancez l'outil depuis une vue en plan, une coupe, une "
                    u"elevation ou une vue 3D.")
            return

        try:
            echelle = active_view.Scale
        except Exception:
            echelle = None

        # ---------------------------------------------------------------- #
        # 0-1. Barre de reglage + clic sur la face                          #
        # ---------------------------------------------------------------- #
        global OFFSET_FACE_FT, DEPTH_BEYOND_FT, MARGE_CADRE_FT, REGLAGES_CM
        prefs = load_prefs()
        barre = BarreOptions(prefs)
        barre.afficher()
        ref = None
        try:
            try:
                ref = uidoc.Selection.PickObject(
                    ObjectType.PointOnElement, FiltreObjets(),
                    u"Cliquez sur la face de l'objet a couper")
            except OperationCanceledException:
                ref = None
            reglages, erreur = barre.lire()
            (premier_nom, premier_id), (gabarit_nom, gabarit_id) = \
                barre.gabarits()
            prefs.update(barre.position())
            prefs["gabarit_premier"] = premier_nom
            prefs["gabarit"] = gabarit_nom
            if reglages is not None:
                prefs.update(reglages)
            save_prefs(prefs)
        finally:
            barre.fermer()

        if ref is None:
            return
        if reglages is None:
            message(erreur + u"\n\nAucune coupe creee.")
            return
        REGLAGES_CM     = reglages
        OFFSET_FACE_FT  = reglages["offset_face_cm"] / 100.0 * M2FT
        DEPTH_BEYOND_FT = reglages["au_dela_objet_cm"] / 100.0 * M2FT
        MARGE_CADRE_FT  = reglages["marge_cadre_cm"] / 100.0 * M2FT

        clic_global = ref.GlobalPoint
        if clic_global is None:
            message(u"Le clic n'a pas renvoye de point sur l'objet.")
            return

        elem_hote = doc.GetElement(ref.ElementId)
        if isinstance(elem_hote, RevitLinkInstance):
            link_doc = elem_hote.GetLinkDocument()
            if link_doc is None or \
                    ref.LinkedElementId == ElementId.InvalidElementId:
                message(u"Le clic n'a pas atteint un element du lien.\n"
                        u"Verifiez que le lien est charge et cliquez "
                        u"directement sur l'objet.")
                return
            elem = link_doc.GetElement(ref.LinkedElementId)
            tr   = elem_hote.GetTotalTransform()
            source = u"lien {}".format(elem_name(elem_hote))
        else:
            elem = elem_hote
            tr   = Transform.CreateTranslation(XYZ.Zero)
            source = u"modele courant"

        if elem is None:
            message(u"Element introuvable.")
            return

        inv = tr.Inverse
        clic_local   = inv.OfPoint(clic_global)
        regard_local = inv.OfVector(active_view.ViewDirection)

        # ---------------------------------------------------------------- #
        # 2. Face cliquee                                                   #
        # ---------------------------------------------------------------- #
        dans_lien = isinstance(elem_hote, RevitLinkInstance)
        solids, meshes, strategie, essais = geometry_of(elem, dans_lien)
        face, uv = None, None
        normale = pt_face = None
        pts_face_loc = pts_obj_loc = None

        # Modele courant : la reference peut deja designer la face
        if not dans_lien:
            try:
                g = elem.GetGeometryObjectFromReference(ref)
                if isinstance(g, Face):
                    res = g.Project(clic_local)
                    if res is not None:
                        face, uv = g, res.UVPoint
            except Exception:
                pass

        if face is None and solids:
            face, uv = face_at_point(solids, clic_local, regard_local)

        if face is not None:
            normale = tr.OfVector(face.ComputeNormal(uv)).Normalize()
            pt_face = tr.OfPoint(face.Evaluate(uv))
            pts_face_loc = face_points(face)
            pts_obj_loc  = solid_points(solids)
        elif meshes:
            r = mesh_face_at_point(meshes, clic_local, regard_local)
            if r is not None:
                n_loc, p_loc, pts_face_loc, pts_obj_loc = r
                normale = tr.OfVector(n_loc).Normalize()
                pt_face = tr.OfPoint(p_loc)
                pts_obj_loc = pts_obj_loc + solid_points(solids)

        if normale is None:
            try:
                cat = elem.Category.Name
            except Exception:
                cat = u"?"
            message(
                u"Impossible de retrouver la face cliquee.\n\n"
                u"Element : {} ({}, id {})\nSource : {}\n\n"
                u"Lectures de geometrie essayees :\n- {}".format(
                    cat, type(elem).__name__, elem.Id.IntegerValue, source,
                    u"\n- ".join(essais)))
            return

        # ---------------------------------------------------------------- #
        # 3. Repere et etendues                                             #
        # ---------------------------------------------------------------- #
        pts_face = [tr.OfPoint(p) for p in pts_face_loc]
        if not pts_face:
            message(u"Impossible de lire le contour de la face.")
            return

        droite, haut = view_frame(normale, pts_face)

        origine = XYZ(pt_face.X + normale.X * OFFSET_FACE_FT,
                      pt_face.Y + normale.Y * OFFSET_FACE_FT,
                      pt_face.Z + normale.Z * OFFSET_FACE_FT)
        xs = [dot(p - origine, droite) for p in pts_face]
        ys = [dot(p - origine, haut) for p in pts_face]
        x0 = min(xs) - MARGE_CADRE_FT
        x1 = max(xs) + MARGE_CADRE_FT
        y0 = min(ys) - MARGE_CADRE_FT
        y1 = max(ys) + MARGE_CADRE_FT

        # Profondeur de l'objet derriere la face (sens du regard = -normale)
        pts_obj = [tr.OfPoint(p) for p in pts_obj_loc] or pts_face
        prof_objet = max([0.0] + [dot(pt_face - p, normale) for p in pts_obj])
        profondeur = OFFSET_FACE_FT + prof_objet + DEPTH_BEYOND_FT
        # Revit refuse une coupe sans profondeur (reglages a 0 sur une face
        # sans epaisseur derriere elle)
        profondeur = max(profondeur, 0.01 * M2FT)

        section_type = get_section_type(doc)
        if section_type is None:
            message(u"Aucun type de vue Coupe dans le projet.")
            return

        nom_vue = next_view_name(doc)

        # ---------------------------------------------------------------- #
        # 4. Creation                                                       #
        # ---------------------------------------------------------------- #
        alertes = []
        t = Transaction(doc, u"STR - Coupe sur face")
        t.Start()
        try:
            vue = None
            for inverse in (False, True):
                box = build_box(origine, droite, haut, normale,
                                x0, x1, y0, y1, profondeur, inverse)
                vue = ViewSection.CreateSection(doc, section_type.Id, box)
                doc.Regenerate()
                # View.ViewDirection pointe vers l'observateur : il doit
                # etre du cote de la normale exterieure de la face.
                if dot(vue.ViewDirection, normale) > 0.9:
                    break
                doc.Delete(vue.Id)
                vue = None
            if vue is None:
                raise Exception(u"Revit n'a pas oriente la coupe face a la "
                                u"face cliquee.")

            # Fond de vue : impose explicitement (5 cm + objet + 5 cm)
            for bip, valeur in (
                    (BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING, 2),
                    (BuiltInParameter.VIEWER_BOUND_OFFSET_FAR, profondeur)):
                try:
                    p = vue.get_Parameter(bip)
                    if p is not None and not p.IsReadOnly:
                        p.Set(valeur)
                except Exception:
                    alertes.append(u"profondeur de vue non imposee")

            try:
                vue.CropBoxActive  = True
                vue.CropBoxVisible = True
            except Exception:
                pass

            vue.Name = nom_vue

            # Ordre : 1) vue detachee de tout gabarit (CreateSection peut
            # poser d'office celui du type de coupe, qui ecraserait le 1er
            # gabarit) ; 2) 1er gabarit copie une fois ; 3) gabarit final
            # associe, avant l'echelle : s'il pilote l'echelle, il gagne et
            # l'ecart est signale juste en dessous.
            try:
                vue.ViewTemplateId = ElementId.InvalidElementId
            except Exception:
                pass

            if premier_id is not None:
                try:
                    vue.ApplyViewTemplateParameters(doc.GetElement(premier_id))
                except Exception as ex_gab:
                    alertes.append(u"1er gabarit '{}' non applique ({})".format(
                        premier_nom, ex_gab))

            if gabarit_id is not None:
                try:
                    if vue.IsValidViewTemplate(gabarit_id):
                        vue.ViewTemplateId = gabarit_id
                        if premier_id is not None and \
                                pilote_filtres(doc.GetElement(gabarit_id)):
                            alertes.append(
                                u"le gabarit final '{}' pilote aussi les "
                                u"filtres : ceux du 1er gabarit '{}' ne "
                                u"s'appliquent pas".format(
                                    gabarit_nom, premier_nom))
                    else:
                        alertes.append(u"gabarit '{}' refuse par Revit pour "
                                       u"cette vue".format(gabarit_nom))
                except Exception:
                    alertes.append(u"gabarit '{}' non applique".format(
                        gabarit_nom))

            if echelle:
                try:
                    vue.Scale = echelle
                except Exception:
                    pass
                if vue.Scale != echelle:
                    gab = doc.GetElement(vue.ViewTemplateId)
                    alertes.append(
                        u"echelle 1:{} imposee par le gabarit '{}' au lieu "
                        u"de 1:{}".format(vue.Scale, elem_name(gab), echelle))

            # Controle du plan de coupe : l'origine du cadre doit etre
            # a 5 cm devant la face.
            try:
                cb = vue.CropBox
                plan = cb.Transform.OfPoint(XYZ(0, 0, cb.Max.Z))
                ecart = dot(plan - pt_face, normale)
                if abs(ecart - OFFSET_FACE_FT) > 0.01 * M2FT:
                    alertes.append(
                        u"plan de coupe a {:.1f} cm de la face au lieu de "
                        u"{:.1f} cm".format(ft_to_cm(ecart),
                                          REGLAGES_CM["offset_face_cm"]))
            except Exception:
                pass

            t.Commit()
        except Exception as ex_creation:
            try:
                if t.GetStatus() == TransactionStatus.Started:
                    t.RollBack()
            except Exception:
                pass
            _show_fatal(u"{} — Creation impossible".format(TOOL_NAME),
                        ex_creation)
            return

        uidoc.ActiveView = vue

        if alertes:
            message(
                u"Coupe {} creee ({}, {}), avec des reserves :\n\n- {}"
                u"\n\nProfondeur objet : {:.1f} cm".format(
                    nom_vue, elem_name(section_type), source,
                    u"\n- ".join(alertes), ft_to_cm(prof_objet)))

    main()

except Exception as _ex:
    _show_fatal(u"{} v{} — Erreur de chargement".format(
        TOOL_NAME, SCRIPT_VERSION), _ex)
