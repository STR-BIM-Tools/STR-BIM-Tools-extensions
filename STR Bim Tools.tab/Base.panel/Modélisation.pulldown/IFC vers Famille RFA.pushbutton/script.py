# -*- coding: utf-8 -*-
# =============================================================================
# CONFIG
# =============================================================================
SCRIPT_VERSION = "2.3.0"
SCRIPT_AUTHOR  = "Tony VARIN"
TOOL_NAME      = "IFC vers Famille RFA"
# =============================================================================
#
# DEUX VOIES DE CONVERSION
#
#  1. Lecture directe (2.0.0, essayee en premier) : lib/str_ifc_geom.py lit
#     les IfcFacetedBrep dans le texte de l'IFC, reoriente les faces, separe
#     les volumes ; chaque volume devient un solide par TessellatedShapeBuilder
#     puis un FreeFormElement dans la famille. Les trous de boulons
#     (IfcRelVoidsElement) sont perces par operation booleenne. Les profiles
#     sont ecartes par leur classe IFC, sans ambiguite.
#     Raison : pour les attaches IdeaConnection, l'importeur IFC de Revit
#     produit des elements que l'export SAT ne sort pas (SAT vide, "Le modele
#     importe est vide"), parce que les faces du fichier ne sont pas orientees
#     de facon coherente.
#
#     2.1.0 : option "Fusionner les solides par element" (un groupe de
#     boulons, une soudure, un tube = un seul solide). Union booleenne ; une
#     piece dont l'union echoue reste un solide separe, rien n'est perdu.
#
#     2.2.0 : coupes IfcBooleanResult DIFFERENCE entre volumes a facettes
#     (extremite d'un tube RRW coupee par sa coiffe), soustraites comme les
#     trous mais sans allongement.
#
#     2.3.0 : zone de depot (glisser-deposer de fichiers IFC ou d'un dossier)
#
#  2. Repli, si l'IFC contient autre chose que des facettes (extrusions,
#     booleens...) : app.OpenIFCDocument(ifc) -> export SAT -> import SAT
#     dans une famille vierge (.rft) -> sauvegarde .rfa
#
# Double-clic sur une ligne ERREUR affiche le detail complet.
#
# 1.4.0 : option "Exclure les profiles". Les logiciels d'assemblage
# (IdeaConnection...) exportent les troncons de poutres et poteaux autour du
# noeud ; ils sont deja dans la maquette et feraient doublon dans la famille.
# Ils sont supprimes du document IFC ouvert (jamais du fichier IFC) avant
# l'export SAT : reperage par GlobalId lu dans le fichier IFC puis compare a
# l'IfcGUID des elements importes, repli par categorie (ossature, poteaux).
# Le statut "A VERIFIER" signale un fichier ou des profiles sont restes.
#
# 1.5.0 : journal dans la fenetre (inventaire apres ouverture IFC, apres
# retrait des profiles, contenu de la vue 3D exportee, taille du SAT, solides
# importes). Vue 3D neuve a chaque conversion. Les avertissements Revit de
# l'import SAT ("Le modele importe est vide") ne bloquent plus le lot : ils
# sont recopies dans le journal et un SAT vide devient une erreur explicite.
#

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
    import os, io, json, tempfile, time
    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    clr.AddReference("WindowsBase")
    clr.AddReference("System")
    clr.AddReference("System.Windows.Forms")
    import System, System.IO, System.Text, System.Windows.Markup
    import System.Windows as SW
    from System.Windows import (Window, GridLength, GridUnitType, Thickness,
                                MessageBox, MessageBoxButton, MessageBoxImage,
                                HorizontalAlignment, VerticalAlignment,
                                WindowStartupLocation, ResizeMode)
    from System.Windows.Controls import (Grid, StackPanel, DataGrid, TextBlock, Button,
                                         Border, DataGridTextColumn, DataGridCheckBoxColumn,
                                         RowDefinition, ColumnDefinition, Orientation,
                                         TextBox, ProgressBar)
    from System.Windows.Media import SolidColorBrush, Color
    from System.Windows.Threading import DispatcherPriority
    from Microsoft.Win32 import OpenFileDialog
    from System.Windows.Forms import FolderBrowserDialog, DialogResult as WFDialogResult
    from System.Collections.Generic import List, IList

    from Autodesk.Revit.DB import (
        FilteredElementCollector, Transaction, ElementId,
        SaveAsOptions, SATExportOptions, SATImportOptions,
        View, View3D, ViewType, ViewFamilyType, ViewFamily,
        ImportPlacement, Options, ViewDetailLevel,
        Solid, GeometryInstance, FreeFormElement, SolidUtils, SubTransaction,
        BuiltInParameter, BuiltInCategory, CategoryType, XYZ,
        TessellatedShapeBuilder, TessellatedFace,
        TessellatedShapeBuilderTarget, TessellatedShapeBuilderFallback,
        BooleanOperationsUtils, BooleanOperationsType,
        IFailuresPreprocessor, FailureProcessingResult, FailureSeverity
    )
    import str_ifc_analyse
    import str_ifc_geom

    PIED_PAR_METRE = 1.0 / 0.3048
    # Allongement des trous a chaque bout avant percage (m)
    ALLONGE_TROU = 0.001

    # Categories de repli quand l'IfcGUID n'est pas lisible
    _CATS_PROFILS = set()
    for _nom_cat in ("OST_StructuralFraming", "OST_StructuralColumns",
                     "OST_Columns"):
        _bic = getattr(BuiltInCategory, _nom_cat, None)
        if _bic is not None:
            _CATS_PROFILS.add(int(_bic))

    app     = __revit__.Application
    doc     = __revit__.ActiveUIDocument.Document
    _FOOTER = u"v{} | STR BIM Tools by Tony Varin".format(SCRIPT_VERSION)

    # -------------------------------------------------------------------------
    # Helpers UI
    # -------------------------------------------------------------------------
    def hex_brush(h):
        h = h.lstrip("#")
        return SolidColorBrush(Color.FromRgb(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))

    def do_events(dispatcher):
        try:
            dispatcher.Invoke(System.Action(lambda: None), DispatcherPriority.Background)
        except Exception:
            pass

    def browse_folder(initial=u""):
        dlg = FolderBrowserDialog()
        dlg.Description = u"Selectionner un dossier"
        if initial and os.path.isdir(initial):
            dlg.SelectedPath = initial
        if dlg.ShowDialog() == WFDialogResult.OK:
            return dlg.SelectedPath
        return None

    def browse_rft(initial=u""):
        dlg = OpenFileDialog()
        dlg.Title  = u"Selectionner un gabarit de famille (.rft)"
        dlg.Filter = u"Gabarit famille Revit (*.rft)|*.rft"
        if initial and os.path.isfile(initial):
            dlg.InitialDirectory = os.path.dirname(initial)
        if dlg.ShowDialog():
            return dlg.FileName
        return None

    def show_error_detail(name, detail):
        td = TaskDialog(u"Detail : " + name)
        td.MainContent     = u"Erreur et journal de la conversion de ce fichier."
        td.ExpandedContent = detail
        td.CommonButtons   = TaskDialogCommonButtons.Close
        td.Show()

    # -------------------------------------------------------------------------
    # Prefs
    # -------------------------------------------------------------------------
    _PREFS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prefs.json")

    def load_prefs():
        try:
            with io.open(_PREFS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_prefs(data):
        try:
            with io.open(_PREFS, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # -------------------------------------------------------------------------
    # Logique de conversion
    # -------------------------------------------------------------------------
    def _get_first_3d_view(a_doc):
        for v in FilteredElementCollector(a_doc).OfClass(View3D).ToElements():
            try:
                if not v.IsTemplate:
                    return v
            except Exception:
                pass
        return None

    def _get_or_create_3d_view(a_doc, log_cb, neuve=False):
        """Retourne une vue 3D existante, ou en cree une (les docs issus
        de OpenIFCDocument n'ont souvent aucune vue 3D)."""
        v = None if neuve else _get_first_3d_view(a_doc)
        if v is not None:
            log_cb(u"Vue 3D existante : " + v.Name)
            return v
        log_cb(u"Creation vue 3D...")
        vft_3d = None
        for vft in FilteredElementCollector(a_doc).OfClass(ViewFamilyType).ToElements():
            try:
                if vft.ViewFamily == ViewFamily.ThreeDimensional:
                    vft_3d = vft
                    break
            except Exception:
                pass
        if vft_3d is None:
            raise Exception(u"Aucun type de vue 3D disponible dans le document IFC.")
        t = Transaction(a_doc, u"STR - Creation vue 3D")
        t.Start()
        try:
            v = View3D.CreateIsometric(a_doc, vft_3d.Id)
            t.Commit()
        except Exception:
            t.RollBack()
            raise
        return v

    def _get_plan_view(a_doc):
        for v in FilteredElementCollector(a_doc).OfClass(View).ToElements():
            try:
                if v.ViewType == ViewType.FloorPlan and not v.IsTemplate:
                    return v
            except Exception:
                pass
        return None

    def _open_family(rft_template, log_cb):
        log_cb(u"Creation famille depuis gabarit...")
        fam_doc   = app.NewFamilyDocument(rft_template)
        plan_view = _get_plan_view(fam_doc)
        if plan_view is None:
            fam_doc.Close(False)
            raise Exception(u"Aucune vue plan dans le gabarit famille.")
        return fam_doc, plan_view

    def _collect_solids(geom_elem):
        """Extrait recursivement tous les solides non vides d'un GeometryElement."""
        solids = []
        if geom_elem is None:
            return solids
        for g in geom_elem:
            try:
                if isinstance(g, Solid):
                    if g.Volume > 1e-9:
                        # Un Solid importe peut contenir N volumes disjoints
                        # (multi-coques) -> les separer en solides individuels
                        try:
                            split = SolidUtils.SplitVolumes(g)
                            solids.extend([s for s in split if s.Volume > 1e-9])
                        except Exception:
                            solids.append(g)
                elif isinstance(g, GeometryInstance):
                    solids.extend(_collect_solids(g.GetInstanceGeometry()))
            except Exception:
                pass
        return solids

    def _save_rfa(fam_doc, rfa_path, log_cb):
        log_cb(u"Sauvegarde RFA...")
        save_opts = SaveAsOptions()
        save_opts.OverwriteExistingFile = True
        fam_doc.SaveAs(rfa_path, save_opts)
        fam_doc.Close(False)

    # -- Conversion directe : facettes IFC -> solides -> famille --------------
    def _solide_facettes(faces):
        """Faces (listes de boucles de points en metres) -> Solid ou None."""
        k = PIED_PAR_METRE
        constructeur = TessellatedShapeBuilder()
        constructeur.OpenConnectedFaceSet(True)
        for face in faces:
            boucles = List[IList[XYZ]]()
            for boucle in face:
                pts = List[XYZ]()
                for pt in boucle:
                    pts.Add(XYZ(pt[0] * k, pt[1] * k, pt[2] * k))
                boucles.Add(pts)
            tf = TessellatedFace(boucles, ElementId.InvalidElementId)
            if constructeur.DoesFaceHaveEnoughLoopsAndVertices(tf):
                constructeur.AddFace(tf)
        constructeur.CloseConnectedFaceSet()
        constructeur.Target = TessellatedShapeBuilderTarget.Solid
        constructeur.Fallback = TessellatedShapeBuilderFallback.Abort
        constructeur.Build()
        resultat = constructeur.GetBuildResult()
        for objet in resultat.GetGeometricalObjects():
            if isinstance(objet, Solid) and objet.Volume > 1e-9:
                return objet
        return None

    def _solide_ou_none(faces):
        try:
            return _solide_facettes(faces)
        except Exception:
            return None

    def _fusionner(solides):
        """
        Union des solides d'un meme element IFC. Retourne (liste, nb_fusions) :
        le solide fusionne en tete, puis ceux dont l'union a echoue.
        """
        if len(solides) < 2:
            return list(solides), 0
        ordre = sorted(solides, key=lambda x: -x.Volume)
        courant = ordre[0]
        restes = []
        nb = 0
        for sol in ordre[1:]:
            try:
                uni = BooleanOperationsUtils.ExecuteBooleanOperation(
                    courant, sol, BooleanOperationsType.Union)
            except Exception:
                uni = None
            somme = courant.Volume + sol.Volume
            if uni is not None and \
                    uni.Volume >= max(courant.Volume, sol.Volume) - 1e-9 and \
                    uni.Volume <= somme * 1.000001 + 1e-9:
                courant = uni
                nb += 1
            else:
                restes.append(sol)
        return [courant] + restes, nb

    def _creer_formes(fam_doc, sol, originaux):
        """
        Cree le FreeFormElement d'un solide. Si le solide fusionne est refuse
        (plusieurs volumes disjoints), essaie volume par volume, puis revient
        aux solides d'origine. Retourne (nb_crees, nb_rates).
        """
        try:
            FreeFormElement.Create(fam_doc, sol)
            return 1, 0
        except Exception:
            pass
        if not originaux:
            return 0, 1
        st = SubTransaction(fam_doc)
        st.Start()
        try:
            morceaux = list(SolidUtils.SplitVolumes(sol))
            if len(morceaux) < 2:
                raise Exception(u"non separable")
            for m in morceaux:
                FreeFormElement.Create(fam_doc, m)
            st.Commit()
            return len(morceaux), 0
        except Exception:
            try:
                st.RollBack()
            except Exception:
                pass
        nb = 0
        rates = 0
        for o in originaux:
            try:
                FreeFormElement.Create(fam_doc, o)
                nb += 1
            except Exception:
                rates += 1
        return nb, rates

    def _strategie_directe(ifc_path, rft_template, rfa_path, log_cb,
                           exclure_profils, bilan):
        """
        Leve str_ifc_geom.NonSupporte AVANT de creer quoi que ce soit si
        l'IFC n'est pas fait de facettes : l'appelant se replie sur le SAT.
        """
        log_cb(u"Lecture directe de la geometrie IFC...")
        exclure = str_ifc_analyse.CLASSES_PROFILS if exclure_profils else ()
        donnees = str_ifc_geom.extraire(ifc_path, exclure)
        produits = donnees["produits"]
        if not produits:
            raise str_ifc_geom.NonSupporte(u"aucun element a facettes")
        for classe, nom, _guid in donnees["exclus"]:
            log_cb(u"   exclu (profile) : {} | {}".format(classe, nom))
        fusionner = bool(bilan.get("fusionner", True))
        bilan["profils_ifc"] = len(donnees["exclus"])
        bilan["retires_guid"] = len(donnees["exclus"])
        avert = bilan.setdefault("avertissements", [])

        fam_doc, _plan = _open_family(rft_template, log_cb)
        t = Transaction(fam_doc, u"STR - Geometrie IFC")
        t.Start()
        avaleur = _Avaleur()
        try:
            fho = t.GetFailureHandlingOptions()
            fho.SetFailuresPreprocessor(avaleur)
            t.SetFailureHandlingOptions(fho)
        except Exception:
            pass
        nb_total = 0
        try:
            for i, pr in enumerate(produits):
                etiquette = u"{} | {} | {}".format(pr["classe"], pr["nom"],
                                                   pr["type"])
                solides = []
                rates = 0
                for vol in pr["volumes"]:
                    sol = _solide_ou_none(vol["faces"])
                    if sol is None:
                        rates += 1
                    else:
                        solides.append(sol)
                # Percage des trous
                nb_trous = 0
                trous_rates = 0
                # trous de boulons (allonges) puis coupes (telles quelles)
                a_soustraire = [str_ifc_geom.allonger(o, ALLONGE_TROU)
                                for o in pr["ouvertures"]]
                a_soustraire += list(pr.get("decoupes") or [])
                for ouv in a_soustraire:
                    outil = _solide_ou_none(ouv["faces"])
                    if outil is None:
                        trous_rates += 1
                        continue
                    perce = False
                    echec = False
                    for idx in range(len(solides)):
                        avant = solides[idx].Volume
                        res = None
                        rate = False
                        try:
                            res = BooleanOperationsUtils.ExecuteBooleanOperation(
                                solides[idx], outil,
                                BooleanOperationsType.Difference)
                        except Exception:
                            rate = True
                        if res is not None and res.Volume > 1e-9:
                            if res.Volume < avant - 1e-9:
                                solides[idx] = res
                                perce = True
                            continue
                        # Resultat vide ou refuse : la piece est-elle
                        # entierement dans l'outil ? Alors elle disparait.
                        try:
                            commun = BooleanOperationsUtils.ExecuteBooleanOperation(
                                solides[idx], outil,
                                BooleanOperationsType.Intersect)
                            if commun is not None and \
                                    commun.Volume >= avant * 0.999:
                                solides[idx] = None
                                perce = True
                                continue
                        except Exception:
                            pass
                        if rate:
                            echec = True
                    solides = [x for x in solides if x is not None]
                    if perce:
                        nb_trous += 1
                    elif echec:
                        trous_rates += 1
                nb_crees = 0
                nb_pieces = len(solides)
                if fusionner and nb_pieces > 1:
                    fusion, _nb_f = _fusionner(solides)
                    # le solide fusionne d'abord (repli sur les pieces
                    # d'origine qu'il contient), puis les pieces restees seules
                    restes = fusion[1:]
                    contenus = [x for x in solides
                                if not any(x is r for r in restes)]
                    n, r = _creer_formes(fam_doc, fusion[0], contenus)
                    nb_crees += n
                    rates += r
                    for sol in restes:
                        n, r = _creer_formes(fam_doc, sol, None)
                        nb_crees += n
                        rates += r
                else:
                    for sol in solides:
                        n, r = _creer_formes(fam_doc, sol, None)
                        nb_crees += n
                        rates += r
                nb_total += nb_crees
                ligne = u"   {} : {} solide(s)".format(etiquette, nb_crees)
                if fusionner and nb_pieces > 1:
                    ligne += u" (fusion de {} pieces)".format(nb_pieces)
                if a_soustraire:
                    ligne += u", {}/{} trou(s) ou coupe(s) applique(s)".format(
                        nb_trous, len(a_soustraire))
                if rates:
                    ligne += u", {} volume(s) NON converti(s)".format(rates)
                    avert.append(u"{} : {} volume(s) non converti(s)".format(
                        etiquette, rates))
                if trous_rates:
                    avert.append(u"{} : {} trou(s) ou coupe(s) non applique(s)".format(
                        etiquette, trous_rates))
                log_cb(ligne)
            if nb_total == 0:
                raise Exception(u"Aucun solide n'a pu etre construit a partir "
                                u"des facettes de l'IFC.")
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            fam_doc.Close(False)
            raise
        for m in avaleur.messages:
            log_cb(u"Revit : " + m)
        log_cb(u"{} solide(s) natif(s) cree(s)".format(nb_total))
        _save_rfa(fam_doc, rfa_path, log_cb)

    # -- Conversion : IFC -> projet Revit -> SAT -> famille ------------------
    def _id_int(eid):
        try:
            return int(eid.Value)
        except AttributeError:
            return int(eid.IntegerValue)

    def _ifc_guid(el, bip):
        p = None
        if bip is not None:
            try:
                p = el.get_Parameter(bip)
            except Exception:
                p = None
        if p is None:
            p = el.LookupParameter("IfcGUID")
        if p is None or not p.HasValue:
            return None
        try:
            return p.AsString()
        except Exception:
            return None

    class _Avaleur(IFailuresPreprocessor):
        """Efface les avertissements (pas de boite modale) et les garde."""

        def __init__(self):
            self.messages = []

        def PreprocessFailures(self, accesseur):
            try:
                for msg in list(accesseur.GetFailureMessages()):
                    try:
                        self.messages.append(msg.GetDescriptionText())
                    except Exception:
                        pass
                    if msg.GetSeverity() == FailureSeverity.Warning:
                        accesseur.DeleteWarning(msg)
            except Exception:
                pass
            return FailureProcessingResult.Continue

    def _inventaire(a_doc, log_cb, titre, vue=None):
        """Journalise les elements modele par categorie. Retourne le total."""
        bip = getattr(BuiltInParameter, "IFC_GUID", None)
        if vue is not None:
            col = FilteredElementCollector(a_doc, vue.Id)
        else:
            col = FilteredElementCollector(a_doc)
        comptes = {}
        nb_guid = 0
        for el in col.WhereElementIsNotElementType():
            try:
                cat = el.Category
                if cat is None or cat.CategoryType != CategoryType.Model:
                    continue
                comptes[cat.Name] = comptes.get(cat.Name, 0) + 1
                if _ifc_guid(el, bip):
                    nb_guid += 1
            except Exception:
                continue
        total = sum(comptes.values())
        log_cb(u"{} : {} element(s) modele, dont {} avec IfcGUID".format(
            titre, total, nb_guid))
        for nom, nb in sorted(comptes.items(), key=lambda x: -x[1]):
            log_cb(u"      {:>5}  {}".format(nb, nom))
        return total

    def _retirer_profils(ifc_doc, ifc_path, log_cb, bilan):
        """
        Supprime du document IFC ouvert les poutres / poteaux / barres.
        Remplit bilan : profils_ifc, retires_guid, retires_cat.
        """
        guids = set()
        for liste in str_ifc_analyse.guids_par_classe(
                ifc_path, str_ifc_analyse.CLASSES_PROFILS).values():
            guids.update(liste)
        bilan["profils_ifc"] = len(guids)
        if not guids:
            return
        log_cb(u"Retrait des profiles ({} dans l'IFC)...".format(len(guids)))
        bip = getattr(BuiltInParameter, "IFC_GUID", None)
        par_guid = []
        par_cat = []
        for el in FilteredElementCollector(ifc_doc).WhereElementIsNotElementType():
            g = _ifc_guid(el, bip)
            if g and g in guids:
                par_guid.append(el.Id)
                continue
            try:
                cat = el.Category
                if cat is not None and _id_int(cat.Id) in _CATS_PROFILS:
                    par_cat.append(el.Id)
            except Exception:
                pass
        # Le repli par categorie ne sert que si aucun GUID n'a ete retrouve :
        # sinon on risquerait de retirer une platine classee en ossature.
        cibles = par_guid if par_guid else par_cat
        log_cb(u"Profiles reperes : {} par IfcGUID, {} par categorie{}".format(
            len(par_guid), len(par_cat),
            u" (repli utilise)" if not par_guid and par_cat else u""))
        for i in cibles:
            try:
                el = ifc_doc.GetElement(i)
                log_cb(u"   suppression : {} | {} | id {}".format(
                    el.Category.Name if el.Category else u"-",
                    el.Name, _id_int(i)))
            except Exception:
                pass
        if not cibles:
            return
        ids = List[ElementId]()
        for i in cibles:
            ids.Add(i)
        t = Transaction(ifc_doc, u"STR - Retrait profiles")
        t.Start()
        try:
            ifc_doc.Delete(ids)
            t.Commit()
        except Exception:
            t.RollBack()
            raise
        if par_guid:
            bilan["retires_guid"] = len(par_guid)
        else:
            bilan["retires_cat"] = len(par_cat)

    def _strategy_via_sat(ifc_path, rft_template, rfa_path, log_cb,
                          exclure_profils=False, bilan=None):
        """
        Ouvre le fichier IFC via OpenIFCDocument (lien/import IFC natif),
        exporte la geometrie en SAT, puis importe le SAT dans une famille vierge.
        """
        name     = os.path.splitext(os.path.basename(ifc_path))[0]
        tmp_dir  = tempfile.gettempdir()
        sat_base = u"STR_tmp_" + name
        sat_path = os.path.join(tmp_dir, sat_base + u".sat")

        # Ouverture IFC via la methode API dediee (cree un cache .ifc.RVT a cote)
        log_cb(u"Ouverture IFC (OpenIFCDocument)...")
        ifc_doc = app.OpenIFCDocument(ifc_path)

        try:
            _inventaire(ifc_doc, log_cb, u"Document IFC ouvert")
            if exclure_profils:
                _retirer_profils(ifc_doc, ifc_path, log_cb,
                                 bilan if bilan is not None else {})
                _inventaire(ifc_doc, log_cb, u"Apres retrait des profiles")

            # Export SAT depuis une vue 3D neuve (visibilite par defaut)
            log_cb(u"Export geometrie SAT...")
            view3d = _get_or_create_3d_view(ifc_doc, log_cb, neuve=True)
            nb_vue = _inventaire(ifc_doc, log_cb,
                                 u"Visible dans la vue 3D exportee", view3d)
            if nb_vue == 0:
                raise Exception(u"Aucun element visible dans la vue 3D du "
                                u"document IFC : rien a exporter (voir le "
                                u"journal).")

            view_ids = List[ElementId]()
            view_ids.Add(view3d.Id)
            sat_opts = SATExportOptions()
            exported = ifc_doc.Export(tmp_dir, sat_base, view_ids, sat_opts)
            ifc_doc.Close(False)
            ifc_doc = None

            if not exported:
                raise Exception(u"Document.Export() a retourne False.")
            log_cb(u"Export SAT : termine")

            # Revit peut ou non ajouter l'extension .sat
            if not os.path.isfile(sat_path):
                alt = os.path.join(tmp_dir, sat_base)
                if os.path.isfile(alt):
                    sat_path = alt
                else:
                    # Chercher tout fichier correspondant dans tmp
                    candidates = [f for f in os.listdir(tmp_dir)
                                  if f.startswith(sat_base) and f.endswith(u".sat")]
                    if candidates:
                        sat_path = os.path.join(tmp_dir, candidates[0])
                    else:
                        raise Exception(u"Fichier SAT introuvable apres export dans : " + tmp_dir)

            try:
                log_cb(u"Fichier SAT : {} ({:.1f} Ko)".format(
                    sat_path, os.path.getsize(sat_path) / 1024.0))
            except Exception:
                pass

            # Import SAT dans famille puis eclatement en FreeFormElements
            fam_doc, plan_view = _open_family(rft_template, log_cb)
            sat_imp_opts           = SATImportOptions()
            sat_imp_opts.Placement = ImportPlacement.Origin
            log_cb(u"Import SAT dans famille...")
            t = Transaction(fam_doc, u"STR - Import geometrie IFC")
            t.Start()
            avaleur = _Avaleur()
            try:
                fho = t.GetFailureHandlingOptions()
                fho.SetFailuresPreprocessor(avaleur)
                t.SetFailureHandlingOptions(fho)
            except Exception:
                pass
            try:
                imp_id = fam_doc.Import(sat_path, sat_imp_opts, plan_view)
                log_cb(u"Import SAT : id {}".format(
                    _id_int(imp_id) if imp_id is not None else u"aucun"))

                # Eclatement : un FreeFormElement natif par solide
                log_cb(u"Eclatement en solides natifs...")
                nb_ff = 0
                imp_el = fam_doc.GetElement(imp_id)
                if imp_el is not None:
                    g_opts             = Options()
                    g_opts.DetailLevel = ViewDetailLevel.Fine
                    solids = _collect_solids(imp_el.get_Geometry(g_opts))
                    log_cb(u"Solides lus dans l'import SAT : {}".format(len(solids)))
                    if not solids:
                        raise Exception(u"L'import SAT ne contient aucun solide "
                                        u"(modele importe vide).")
                else:
                    raise Exception(u"Import SAT sans element : modele importe vide.")
                    for idx, solid in enumerate(solids):
                        try:
                            FreeFormElement.Create(fam_doc, solid)
                            nb_ff += 1
                        except Exception:
                            pass  # solide non convertible -> reste dans l'import
                        if idx % 10 == 0:
                            log_cb(u"Eclatement... {}/{} solides".format(idx + 1, len(solids)))

                # Supprimer l'import fige seulement si TOUT a ete converti
                # (sinon on garderait les deux et les solides rates seraient perdus)
                if nb_ff > 0 and nb_ff == len(solids):
                    fam_doc.Delete(imp_id)
                log_cb(u"{} solide(s) natif(s) cree(s)".format(nb_ff))

                t.Commit()
                for m in avaleur.messages:
                    log_cb(u"Revit : " + m)
            except Exception:
                for m in avaleur.messages:
                    log_cb(u"Revit : " + m)
                if t.HasStarted() and not t.HasEnded():
                    t.RollBack()
                fam_doc.Close(False)
                raise
            _save_rfa(fam_doc, rfa_path, log_cb)

        finally:
            try:
                if ifc_doc is not None:
                    ifc_doc.Close(False)
            except Exception:
                pass
            try:
                if os.path.isfile(sat_path):
                    os.remove(sat_path)
            except Exception:
                pass
            # OpenIFCDocument cree un cache "fichier.ifc.RVT" a cote de l'IFC
            for cache_ext in (u".ifc.RVT", u".ifc.rvt"):
                cache = os.path.splitext(ifc_path)[0] + cache_ext
                try:
                    if os.path.isfile(cache):
                        os.remove(cache)
                except Exception:
                    pass

    def convert_ifc_to_rfa(ifc_path, rft_template, output_folder, log_cb,
                           exclure_profils=False, bilan=None):
        """
        Convertit un fichier IFC en RFA : lecture directe des facettes, sinon
        OpenIFCDocument + SAT intermediaire.
        Retourne (True, rfa_path) ou (False, detail_erreur_complet).
        """
        name     = os.path.splitext(os.path.basename(ifc_path))[0]
        rfa_path = os.path.join(output_folder, name + u".rfa")
        if bilan is None:
            bilan = {}
        try:
            try:
                _strategie_directe(ifc_path, rft_template, rfa_path, log_cb,
                                   exclure_profils, bilan)
                bilan["voie"] = u"directe"
                return True, rfa_path
            except str_ifc_geom.NonSupporte as ex_ns:
                log_cb(u"Lecture directe impossible ({}) : passage par "
                       u"l'import Revit + SAT.".format(ex_ns))
                bilan.clear()
            _strategy_via_sat(ifc_path, rft_template, rfa_path, log_cb,
                              exclure_profils, bilan)
            bilan["voie"] = u"SAT"
            return True, rfa_path
        except Exception as ex:
            return False, u"{}\n\n{}".format(str(ex), traceback.format_exc())

    # -------------------------------------------------------------------------
    # Modele de donnees
    # -------------------------------------------------------------------------
    class IfcRow(object):
        def __init__(self, ifc_path):
            self.IsSelected = True
            self.Nom        = os.path.splitext(os.path.basename(ifc_path))[0]
            self.Taille     = u"{:.1f} Ko".format(os.path.getsize(ifc_path) / 1024.0)
            self.Statut     = u"En attente"
            self._path      = ifc_path
            self._error     = u""  # detail complet en cas d'erreur
            self._journal   = []

        def toggle(self):
            self.IsSelected = not self.IsSelected

    # -------------------------------------------------------------------------
    # XAML (ASCII strict -- accents assignes apres chargement)
    # -------------------------------------------------------------------------
    XAML = """<Window
        xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="PLACEHOLDER" Width="1280" Height="720" MinWidth="900" MinHeight="520"
        WindowStartupLocation="CenterScreen" Background="White" ResizeMode="CanResize" AllowDrop="True">
      <Grid>
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" Background="#2F6496" Padding="14,9">
          <TextBlock x:Name="lbl_titre" FontSize="13" FontWeight="SemiBold" Foreground="White"/>
        </Border>

        <Border Grid.Row="1" Background="#F0F6FF" BorderBrush="#C0D0E0"
                BorderThickness="0,0,0,1" Padding="10,8">
          <Grid>
            <Grid.ColumnDefinitions>
              <ColumnDefinition Width="110"/>
              <ColumnDefinition Width="*"/>
              <ColumnDefinition Width="85"/>
            </Grid.ColumnDefinitions>
            <Grid.RowDefinitions>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
            </Grid.RowDefinitions>
            <StackPanel Grid.Row="3" Grid.Column="1" Margin="0,5,0,2">
              <CheckBox x:Name="chk_profils" FontSize="11" Margin="0,0,0,4"/>
              <CheckBox x:Name="chk_fusion" FontSize="11"/>
            </StackPanel>

            <TextBlock x:Name="lbl_src" Grid.Row="0" Grid.Column="0"
                       FontSize="11" FontWeight="SemiBold"
                       VerticalAlignment="Center" Margin="0,3,8,3"/>
            <TextBox x:Name="txt_src" Grid.Row="0" Grid.Column="1"
                     Height="24" FontSize="11" IsReadOnly="True"
                     Background="White" BorderBrush="#C0D0E0" Padding="4,2" Margin="0,3,4,3"
                     VerticalContentAlignment="Center"/>
            <Button x:Name="btn_src" Grid.Row="0" Grid.Column="2"
                    Height="24" FontSize="11"
                    Background="#3498DB" Foreground="White" BorderThickness="0" Margin="0,3,0,3"/>

            <TextBlock x:Name="lbl_out" Grid.Row="1" Grid.Column="0"
                       FontSize="11" FontWeight="SemiBold"
                       VerticalAlignment="Center" Margin="0,3,8,3"/>
            <TextBox x:Name="txt_out" Grid.Row="1" Grid.Column="1"
                     Height="24" FontSize="11" IsReadOnly="True"
                     Background="White" BorderBrush="#C0D0E0" Padding="4,2" Margin="0,3,4,3"
                     VerticalContentAlignment="Center"/>
            <Button x:Name="btn_out" Grid.Row="1" Grid.Column="2"
                    Height="24" FontSize="11"
                    Background="#3498DB" Foreground="White" BorderThickness="0" Margin="0,3,0,3"/>

            <TextBlock x:Name="lbl_rft" Grid.Row="2" Grid.Column="0"
                       FontSize="11" FontWeight="SemiBold"
                       VerticalAlignment="Center" Margin="0,3,8,3"/>
            <TextBox x:Name="txt_rft" Grid.Row="2" Grid.Column="1"
                     Height="24" FontSize="11" IsReadOnly="True"
                     Background="White" BorderBrush="#C0D0E0" Padding="4,2" Margin="0,3,4,3"
                     VerticalContentAlignment="Center"/>
            <Button x:Name="btn_rft" Grid.Row="2" Grid.Column="2"
                    Height="24" FontSize="11"
                    Background="#3498DB" Foreground="White" BorderThickness="0" Margin="0,3,0,3"/>
          </Grid>
        </Border>

        <Grid Grid.Row="2">
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="*" MinWidth="320"/>
            <ColumnDefinition Width="5"/>
            <ColumnDefinition Width="*" MinWidth="260"/>
          </Grid.ColumnDefinitions>
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>
          <Border x:Name="zone_depot" Grid.Row="2" Grid.Column="0" Background="#F4F8FC"
                  BorderBrush="#C0D0E0" BorderThickness="0,1,0,0" Padding="8" AllowDrop="True">
            <Grid Height="56">
              <Rectangle Stroke="#2F6496" StrokeThickness="1.5" StrokeDashArray="4 3"
                         RadiusX="6" RadiusY="6" Fill="Transparent"/>
              <StackPanel VerticalAlignment="Center" HorizontalAlignment="Center">
                <TextBlock x:Name="lbl_depot" FontSize="12" FontWeight="SemiBold"
                           Foreground="#2F6496" HorizontalAlignment="Center"/>
                <TextBlock x:Name="lbl_depot2" FontSize="10" Foreground="#888888"
                           HorizontalAlignment="Center" Margin="0,2,0,0"/>
              </StackPanel>
            </Grid>
          </Border>
          <Border Grid.Row="0" Grid.Column="0" Background="#F5F5F5" BorderBrush="#C0D0E0"
                  BorderThickness="0,0,0,1" Padding="8,5">
            <StackPanel Orientation="Horizontal">
              <Button x:Name="btn_all" Width="90" Height="22" FontSize="11"
                      Background="#2ECC71" Foreground="White" BorderThickness="0" Margin="0,0,6,0"/>
              <Button x:Name="btn_none" Width="100" Height="22" FontSize="11"
                      Background="#E74C3C" Foreground="White" BorderThickness="0" Margin="0,0,12,0"/>
              <TextBlock x:Name="lbl_count" FontSize="11" VerticalAlignment="Center"
                         Foreground="#2F6496" FontWeight="SemiBold"/>
              <TextBlock x:Name="lbl_hint" FontSize="10" VerticalAlignment="Center"
                         Foreground="#888888" Margin="16,0,0,0"/>
            </StackPanel>
          </Border>
          <DataGrid x:Name="dg_main" Grid.Row="1" Grid.Column="0"
                    AutoGenerateColumns="False" IsReadOnly="False"
                    AlternatingRowBackground="#E8F0FA" RowBackground="White"
                    GridLinesVisibility="Horizontal" BorderThickness="0"
                    HeadersVisibility="Column" CanUserResizeColumns="True" CanUserSortColumns="True"
                    FontSize="12" SelectionMode="Single">
            <DataGrid.ColumnHeaderStyle>
              <Style TargetType="DataGridColumnHeader">
                <Setter Property="Background" Value="#D0E4F7"/>
                <Setter Property="FontWeight" Value="SemiBold"/>
                <Setter Property="Padding" Value="6,3"/>
              </Style>
            </DataGrid.ColumnHeaderStyle>
            <DataGrid.Columns>
              <DataGridCheckBoxColumn x:Name="col_sel" Binding="{Binding IsSelected}"
                                      Width="36" SortMemberPath="IsSelected"/>
              <DataGridTextColumn x:Name="col_nom" Binding="{Binding Nom}"
                                  Width="*" IsReadOnly="True"/>
              <DataGridTextColumn x:Name="col_taille" Binding="{Binding Taille}"
                                  Width="90" IsReadOnly="True"/>
              <DataGridTextColumn x:Name="col_statut" Binding="{Binding Statut}"
                                  Width="130" IsReadOnly="True"/>
            </DataGrid.Columns>
          </DataGrid>
          <GridSplitter Grid.Row="0" Grid.Column="1" Grid.RowSpan="3" Width="5"
                        HorizontalAlignment="Stretch" VerticalAlignment="Stretch"
                        Background="#C0D0E0"/>
          <Border Grid.Row="0" Grid.Column="2" Grid.RowSpan="3">
            <DockPanel>
              <Border DockPanel.Dock="Top" Background="#F5F5F5" BorderBrush="#C0D0E0"
                      BorderThickness="0,0,0,1" Padding="8,5">
                <DockPanel>
                  <StackPanel Orientation="Horizontal" DockPanel.Dock="Right">
                    <Button x:Name="btn_copier_journal" Height="22" Padding="8,0" FontSize="11"
                            Background="#E0E0E0" BorderThickness="0" Margin="0,0,6,0"/>
                    <Button x:Name="btn_vider_journal" Height="22" Padding="8,0" FontSize="11"
                            Background="#E0E0E0" BorderThickness="0"/>
                  </StackPanel>
                  <TextBlock x:Name="lbl_journal" FontSize="11" FontWeight="SemiBold"
                             Foreground="#2F6496" VerticalAlignment="Center"/>
                </DockPanel>
              </Border>
              <TextBox x:Name="txt_journal" IsReadOnly="True" FontFamily="Consolas"
                       FontSize="11" TextWrapping="NoWrap" BorderThickness="0"
                       Background="#FAFCFF" Padding="6,4"
                       VerticalScrollBarVisibility="Auto"
                       HorizontalScrollBarVisibility="Auto"/>
            </DockPanel>
          </Border>
        </Grid>

        <Border Grid.Row="3" Background="#F0F6FF" BorderBrush="#C0D0E0"
                BorderThickness="0,1,0,0" Padding="10,6">
          <StackPanel>
            <TextBlock x:Name="lbl_prog" FontSize="11" Foreground="#2F6496" Margin="0,0,0,4"/>
            <ProgressBar x:Name="pb_main" Height="10" Minimum="0" Maximum="100" Value="0"
                         Background="#E0E0E0" Foreground="#2ECC71"/>
          </StackPanel>
        </Border>

        <Border Grid.Row="4" BorderThickness="0,1,0,0" BorderBrush="#C0D0E0"
                Background="#F5F5F5" Padding="0,6">
          <Grid>
            <TextBlock x:Name="lbl_footer" FontSize="10" Foreground="#888888"
                       VerticalAlignment="Center" Margin="8,0,0,0"/>
            <StackPanel HorizontalAlignment="Right" Orientation="Horizontal" Margin="0,0,8,0">
              <Button x:Name="btn_convert" Width="110" Height="28"
                      Background="#2ECC71" Foreground="White" FontWeight="SemiBold"
                      BorderThickness="0" Margin="0,0,6,0" IsEnabled="False"/>
              <Button x:Name="btn_close" Width="90" Height="28"
                      Background="#E74C3C" Foreground="White" FontWeight="SemiBold"
                      BorderThickness="0"/>
            </StackPanel>
          </Grid>
        </Border>
      </Grid>
    </Window>"""

    # -------------------------------------------------------------------------
    # Main
    # -------------------------------------------------------------------------
    def main():
        prefs = load_prefs()
        rows  = []

        stream = System.IO.MemoryStream(System.Text.Encoding.UTF8.GetBytes(XAML))
        win    = System.Windows.Markup.XamlReader.Load(stream)
        win.Title = TOOL_NAME

        win.FindName("lbl_titre").Text   = u"{}  |  Revit {}".format(TOOL_NAME, app.VersionNumber)
        win.FindName("lbl_footer").Text  = _FOOTER
        win.FindName("lbl_src").Text     = u"Dossier IFC :"
        win.FindName("lbl_out").Text     = u"Dossier sortie :"
        win.FindName("lbl_rft").Text     = u"Gabarit (.rft) :"
        win.FindName("lbl_hint").Text    = u"Double-clic : journal du fichier"
        win.FindName("lbl_depot").Text   = u"D\u00e9poser ici des fichiers IFC ou un dossier"
        win.FindName("lbl_depot2").Text  = (u"Les fichiers d\u00e9pos\u00e9s s'ajoutent \u00e0 la liste "
                                            u"(d\u00e9p\u00f4t possible partout dans la fen\u00eatre)")
        txt_journal = win.FindName("txt_journal")
        win.FindName("lbl_journal").Text = u"Journal"
        win.FindName("btn_copier_journal").Content = u"Copier"
        win.FindName("btn_vider_journal").Content = u"Vider"

        def _journal(msg):
            ligne = u"[{}] {}\n".format(time.strftime("%H:%M:%S"), msg)
            txt_journal.AppendText(ligne)
            txt_journal.ScrollToEnd()

        def _copier_journal(s, e):
            try:
                SW.Clipboard.SetText(txt_journal.Text or u" ")
            except Exception:
                pass

        def _vider_journal(s, e):
            txt_journal.Clear()

        win.FindName("btn_copier_journal").Click += _copier_journal
        win.FindName("btn_vider_journal").Click += _vider_journal
        _journal(u"{} v{} | Revit {}".format(TOOL_NAME, SCRIPT_VERSION,
                                             app.VersionNumber))
        win.FindName("btn_src").Content  = u"Parcourir..."
        win.FindName("btn_out").Content  = u"Parcourir..."
        win.FindName("btn_rft").Content  = u"Parcourir..."
        win.FindName("btn_all").Content  = u"Tout cocher"
        win.FindName("btn_none").Content = u"Tout decocher"
        win.FindName("btn_convert").Content = u"Convertir"
        win.FindName("btn_close").Content   = u"Fermer"

        col_sel    = win.FindName("col_sel")
        col_nom    = win.FindName("col_nom")
        col_taille = win.FindName("col_taille")
        col_statut = win.FindName("col_statut")
        if col_sel    is not None: col_sel.Header    = u""
        if col_nom    is not None: col_nom.Header    = u"Nom du fichier IFC"
        if col_taille is not None: col_taille.Header = u"Taille"
        if col_statut is not None: col_statut.Header = u"Statut"

        txt_src     = win.FindName("txt_src")
        txt_out     = win.FindName("txt_out")
        txt_rft     = win.FindName("txt_rft")
        dg          = win.FindName("dg_main")
        lbl_count   = win.FindName("lbl_count")
        btn_convert = win.FindName("btn_convert")
        lbl_prog    = win.FindName("lbl_prog")
        pb          = win.FindName("pb_main")

        if prefs.get("src_folder"):    txt_src.Text = prefs["src_folder"]
        if prefs.get("out_folder"):    txt_out.Text = prefs["out_folder"]
        if prefs.get("rft_template"):  txt_rft.Text = prefs["rft_template"]
        else:
            # Gabarit modele generique livre avec Revit (FR puis EN)
            try:
                dossier_rft = app.FamilyTemplatePath or u""
            except Exception:
                dossier_rft = u""
            for _n in (u"Mod\u00e8le g\u00e9n\u00e9rique m\u00e9trique.rft",
                       u"Metric Generic Model.rft",
                       u"Generic Model.rft"):
                _c = os.path.join(dossier_rft, _n)
                if dossier_rft and os.path.isfile(_c):
                    txt_rft.Text = _c
                    break

        chk_profils = win.FindName("chk_profils")
        chk_profils.Content = (u"Exclure les profil\u00e9s (poutres, poteaux, "
                               u"barres) : garder platines, raidisseurs et boulons")
        chk_profils.ToolTip = (u"Pour les attaches IdeaConnection : les tron\u00e7ons "
                               u"de profil\u00e9s autour du n\u0153ud sont d\u00e9j\u00e0 "
                               u"dans la maquette.")
        chk_profils.IsChecked = bool(prefs.get("exclure_profils", True))

        def _on_profils(s, e):
            prefs["exclure_profils"] = bool(chk_profils.IsChecked)
            save_prefs(prefs)
        chk_profils.Checked   += _on_profils
        chk_profils.Unchecked += _on_profils

        chk_fusion = win.FindName("chk_fusion")
        chk_fusion.Content = (u"Fusionner les solides par \u00e9l\u00e9ment (un groupe "
                              u"de boulons, une soudure, un tube = un solide)")
        chk_fusion.ToolTip = (u"Familles plus l\u00e9g\u00e8res. Une pi\u00e8ce dont "
                              u"la fusion \u00e9choue reste un solide s\u00e9par\u00e9.")
        chk_fusion.IsChecked = bool(prefs.get("fusionner", True))

        def _on_fusion(s, e):
            prefs["fusionner"] = bool(chk_fusion.IsChecked)
            save_prefs(prefs)
        chk_fusion.Checked   += _on_fusion
        chk_fusion.Unchecked += _on_fusion

        def _refresh_dg():
            dg.ItemsSource = None
            dg.ItemsSource = rows

        def _update_count():
            sel = sum(1 for r in rows if r.IsSelected)
            lbl_count.Text = u"{} fichier(s) IFC  |  {} selectionne(s)".format(len(rows), sel)

        def _update_btn():
            ok = (bool(txt_src.Text.strip()) and
                  bool(txt_out.Text.strip()) and
                  bool(txt_rft.Text.strip()) and
                  any(r.IsSelected for r in rows))
            btn_convert.IsEnabled = ok

        def _scan_ifc():
            src = txt_src.Text.strip()
            rows[:] = []
            if src and os.path.isdir(src):
                for f in sorted(os.listdir(src)):
                    if f.lower().endswith(u".ifc"):
                        rows.append(IfcRow(os.path.join(src, f)))
            _refresh_dg()
            _update_count()
            _update_btn()

        zone_depot = win.FindName("zone_depot")

        def _ajouter_fichiers(chemins):
            # Ajoute des IFC a la liste sans la vider ; rend (ajoutes, doublons).
            connus = set(os.path.normcase(os.path.abspath(r._path)) for r in rows)
            ajoutes = 0
            doublons = 0
            for c in chemins:
                if not c.lower().endswith(u".ifc") or not os.path.isfile(c):
                    continue
                cle = os.path.normcase(os.path.abspath(c))
                if cle in connus:
                    doublons += 1
                    continue
                connus.add(cle)
                rows.append(IfcRow(c))
                ajoutes += 1
            return ajoutes, doublons

        def _zone_survol(actif):
            try:
                zone_depot.Background = SolidColorBrush(
                    Color.FromRgb(0xD0, 0xE4, 0xF7) if actif
                    else Color.FromRgb(0xF4, 0xF8, 0xFC))
            except Exception:
                pass

        def on_drag_over(s, e):
            try:
                if e.Data.GetDataPresent(SW.DataFormats.FileDrop):
                    e.Effects = SW.DragDropEffects.Copy
                    _zone_survol(True)
                else:
                    e.Effects = getattr(SW.DragDropEffects, "None")
                e.Handled = True
            except Exception:
                pass

        def on_drag_leave(s, e):
            _zone_survol(False)

        def on_drop(s, e):
            _zone_survol(False)
            try:
                e.Handled = True
                if not win.FindName("btn_close").IsEnabled:
                    return  # conversion en cours : liste figee
                if not e.Data.GetDataPresent(SW.DataFormats.FileDrop):
                    return
                chemins = []
                ignores = 0
                for c in e.Data.GetData(SW.DataFormats.FileDrop):
                    if os.path.isdir(c):
                        for f in sorted(os.listdir(c)):
                            if f.lower().endswith(u".ifc"):
                                chemins.append(os.path.join(c, f))
                    elif c.lower().endswith(u".ifc"):
                        chemins.append(c)
                    else:
                        ignores += 1
                ajoutes, doublons = _ajouter_fichiers(chemins)
                if ajoutes and not txt_out.Text.strip():
                    txt_out.Text = os.path.dirname(chemins[0])
                    prefs["out_folder"] = txt_out.Text
                    save_prefs(prefs)
                _refresh_dg()
                _update_count()
                _update_btn()
                msg = u"D\u00e9p\u00f4t : {} fichier(s) ajout\u00e9(s)".format(ajoutes)
                if doublons:
                    msg += u", {} d\u00e9j\u00e0 dans la liste".format(doublons)
                if ignores:
                    msg += u", {} ignor\u00e9(s) (pas un .ifc)".format(ignores)
                _journal(msg)
            except Exception as ex:
                try:
                    _journal(u"D\u00e9p\u00f4t refus\u00e9 : {}".format(ex))
                except Exception:
                    pass

        win.DragOver  += on_drag_over
        win.DragLeave += on_drag_leave
        win.Drop      += on_drop

        def on_src(s, e):
            folder = browse_folder(txt_src.Text)
            if folder:
                txt_src.Text = folder
                prefs["src_folder"] = folder
                save_prefs(prefs)
                _scan_ifc()

        def on_out(s, e):
            folder = browse_folder(txt_out.Text)
            if folder:
                txt_out.Text = folder
                prefs["out_folder"] = folder
                save_prefs(prefs)
                _update_btn()

        def on_rft(s, e):
            rft = browse_rft(txt_rft.Text)
            if rft:
                txt_rft.Text = rft
                prefs["rft_template"] = rft
                save_prefs(prefs)
                _update_btn()

        def on_all(s, e):
            for r in rows: r.IsSelected = True
            _refresh_dg(); _update_count(); _update_btn()

        def on_none(s, e):
            for r in rows: r.IsSelected = False
            _refresh_dg(); _update_count(); _update_btn()

        def on_cell_changed(s, e):
            if dg.CurrentColumn and dg.CurrentColumn.DisplayIndex == 0:
                if dg.CurrentItem:
                    dg.CurrentItem.toggle()
                _refresh_dg(); _update_count(); _update_btn()

        def on_double_click(s, e):
            row = dg.SelectedItem
            if row is None:
                return
            detail = u""
            if row._error:
                detail += row._error + u"\n\n"
            if row._journal:
                detail += u"JOURNAL\n" + u"\n".join(row._journal)
            if detail:
                show_error_detail(row.Nom, detail)

        def on_convert(s, e):
            selected = [r for r in rows if r.IsSelected]
            if not selected:
                return

            rft   = txt_rft.Text.strip()
            out   = txt_out.Text.strip()
            total = len(selected)

            if not os.path.isfile(rft):
                MessageBox.Show(u"Gabarit .rft introuvable :\n" + rft,
                                TOOL_NAME, MessageBoxButton.OK, MessageBoxImage.Warning)
                return

            if not os.path.isdir(out):
                try:
                    os.makedirs(out)
                except Exception as ex_mkdir:
                    MessageBox.Show(u"Impossible de creer le dossier de sortie :\n" + str(ex_mkdir),
                                    TOOL_NAME, MessageBoxButton.OK, MessageBoxImage.Error)
                    return

            btn_convert.IsEnabled               = False
            win.FindName("btn_close").IsEnabled = False
            nb_ok  = 0
            nb_err = 0
            dispatcher = win.Dispatcher

            for i, row in enumerate(selected):
                pb.Value      = int(100.0 * i / total)
                lbl_prog.Text = u"[{}/{}]  {}".format(i + 1, total, row.Nom)
                row.Statut    = u"En cours..."
                row._error    = u""
                row._journal  = []
                _journal(u"===== [{}/{}] {} =====".format(i + 1, total, row._path))
                _refresh_dg()
                do_events(dispatcher)

                def _log(msg, _row=row, _i=i, _total=total):
                    lbl_prog.Text = u"[{}/{}]  {}  --  {}".format(_i + 1, _total, _row.Nom, msg)
                    _row._journal.append(msg)
                    _journal(msg)
                    do_events(dispatcher)

                bilan = {"fusionner": bool(chk_fusion.IsChecked)}
                ok, result = convert_ifc_to_rfa(row._path, rft, out, _log,
                                                bool(chk_profils.IsChecked), bilan)

                if ok:
                    row.Statut = u"OK"
                    nb_ok += 1
                    _journal(u"OK -> " + result)
                    if chk_profils.IsChecked and bilan.get("profils_ifc"):
                        nb_g = bilan.get("retires_guid", 0)
                        nb_c = bilan.get("retires_cat", 0)
                        detail = (u"Profiles dans l'IFC : {}\n"
                                  u"Retires par IfcGUID : {}\n"
                                  u"Retires par categorie (repli) : {}").format(
                                      bilan["profils_ifc"], nb_g, nb_c)
                        if nb_g + nb_c == 0:
                            row.Statut = u"A VERIFIER"
                            row._error = (u"Aucun profile n'a pu etre retire : "
                                          u"la famille contient les troncons de "
                                          u"poutres.\n\n" + detail)
                        elif nb_c or nb_g < bilan["profils_ifc"]:
                            row.Statut = u"A VERIFIER"
                            row._error = (u"Retrait partiel ou par categorie : "
                                          u"controler la famille.\n\n" + detail)
                    if bilan.get("avertissements"):
                        row.Statut = u"A VERIFIER"
                        row._error = (u"Elements incomplets dans la famille :\n  "
                                      + u"\n  ".join(bilan["avertissements"]))
                        for _a in bilan["avertissements"]:
                            _journal(u"A VERIFIER : " + _a)
                else:
                    row.Statut = u"ERREUR"
                    row._error = result
                    nb_err += 1
                    _journal(u"ERREUR : " + result.split(u"\n")[0])
                    lbl_prog.Text = u"Erreur sur {} (double-clic pour details)".format(row.Nom)

                _refresh_dg()
                do_events(dispatcher)

            pb.Value      = 100
            lbl_prog.Text = u"Termine : {} OK  |  {} erreur(s)".format(nb_ok, nb_err)
            win.FindName("btn_close").IsEnabled = True
            _update_btn()

            icon = MessageBoxImage.Information if nb_err == 0 else MessageBoxImage.Warning
            nb_verif = sum(1 for r in selected if r.Statut == u"A VERIFIER")
            hint = u"\nDouble-cliquez sur une ligne ERREUR pour voir le detail." if nb_err > 0 else u""
            if nb_verif:
                hint += (u"\n{} famille(s) A VERIFIER : profiles pas tous retires "
                         u"(double-clic sur la ligne).").format(nb_verif)
            MessageBox.Show(
                u"Conversion terminee !\n\n{} famille(s) creee(s)\n{} erreur(s){}".format(
                    nb_ok, nb_err, hint),
                TOOL_NAME, MessageBoxButton.OK, icon)

        win.FindName("btn_src").Click         += on_src
        win.FindName("btn_out").Click         += on_out
        win.FindName("btn_rft").Click         += on_rft
        win.FindName("btn_all").Click         += on_all
        win.FindName("btn_none").Click        += on_none
        btn_convert.Click                     += on_convert
        win.FindName("btn_close").Click       += lambda s, e: win.Close()
        dg.CurrentCellChanged                 += on_cell_changed
        dg.MouseDoubleClick                   += on_double_click

        _scan_ifc()
        win.ShowDialog()

    main()

except Exception as _ex:
    _show_fatal(u"{} v{} -- Erreur de chargement".format(TOOL_NAME, SCRIPT_VERSION), _ex)
