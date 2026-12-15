# -*- coding: utf-8 -*-
# =============================================================================
# CONFIG
# =============================================================================
SCRIPT_VERSION = "1.0.2"
SCRIPT_AUTHOR  = "Tony VARIN"
TOOL_NAME      = "Import IFC"
# =============================================================================
#
# Import IFC par lot, avec plus de choix que la commande Revit "Lier IFC".
#
#  1. ANALYSE AVANT IMPORT (lib/str_ifc_analyse.py, lecture du texte STEP,
#     sans Revit) : schema, logiciel, auteur, unite, georeferencement
#     (IfcMapConversion LV95/LV03, lat/long du site), etages, nombre
#     d'entites par classe, points d'attention (proxys, pas de georef...).
#
#  2. DEUX MODES
#     - Lier : app.OpenIFCDocument (Action = Link) produit le cache
#       ".ifc.RVT", puis RevitLinkType.CreateFromIFC + RevitLinkInstance.Create
#       dans la maquette active. Repli sur RevitLinkType.Create (lien du RVT
#       cache) si CreateFromIFC n'est pas disponible.
#     - Ouvrir en RVT : OpenIFCDocument (Action = Open) puis SaveAs en .rvt
#       dans le dossier choisi.
#
#  3. OPTIONS QUE LA COMMANDE REVIT N'OFFRE PAS EN UNE FOIS
#     position (origine / partagees / centre), cache .ifc.RVT dans un dossier
#     local (IFC en lecture seule sur le reseau ou ACC), sous-projet cree ou
#     repris, epinglage, vue 3D cadree sur le lien, mise a jour d'un IFC deja
#     lie, rapport des categories Revit obtenues apres import.
#
# Toute ecriture dans la maquette passe par une transaction nommee
# "STR - Import IFC" : Ctrl+Z l'annule. A essayer d'abord sur une copie.
# =============================================================================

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
    import os
    import time

    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    clr.AddReference("WindowsBase")
    clr.AddReference("System")
    clr.AddReference("System.Windows.Forms")

    import System
    import System.IO
    import System.Text
    import System.Windows.Markup
    from System.Windows import (Clipboard, DataFormats, MessageBox,
                                MessageBoxButton, MessageBoxImage,
                                MessageBoxResult, Visibility)
    from System.Windows.Threading import DispatcherPriority
    from Microsoft.Win32 import OpenFileDialog
    from System.Windows.Forms import (DialogResult as WFDialogResult,
                                      FolderBrowserDialog)

    from Autodesk.Revit.DB import (BuiltInParameter, CategoryType, Element,
                                   ElementId, ExternalFileUtils,
                                   FailureProcessingResult, FailureSeverity,
                                   FilteredElementCollector,
                                   FilteredWorksetCollector,
                                   IFailuresPreprocessor, ImportPlacement,
                                   ModelPathUtils, RevitLinkInstance,
                                   RevitLinkOptions, RevitLinkType,
                                   SaveAsOptions, Transaction, View3D,
                                   ViewFamily, ViewFamilyType, Workset,
                                   WorksetKind, WorksetTable, XYZ)

    # Options d'import IFC : namespace Autodesk.Revit.DB.IFC. Import defensif :
    # sans elles, l'outil reste utilisable avec les options par defaut.
    try:
        from Autodesk.Revit.DB.IFC import (IFCImportAction, IFCImportIntent,
                                           IFCImportOptions)
    except ImportError:
        IFCImportAction = None
        IFCImportIntent = None
        IFCImportOptions = None

    import str_ifc_analyse

    uidoc = __revit__.ActiveUIDocument
    doc = uidoc.Document
    app = __revit__.Application

    _FOOTER = u"v{0} | STR BIM Tools by Tony Varin".format(SCRIPT_VERSION)
    _PREFS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "prefs.json")
    EXTENSIONS = (".ifc", ".ifczip", ".ifcxml")
    PIED_PAR_METRE = 1.0 / 0.3048

    # ======================================================================
    # Preferences
    # ======================================================================
    DEFAUTS = {
        "mode": "lier",                 # lier | ouvrir
        "intention": "Reference",       # Reference | Parametric
        "auto_join": True,
        "axes": True,                   # AutocorrectOffAxisLines
        "forcer": False,                # ForceImport (ignore le cache)
        "cache": "ifc",                 # ifc (a cote) | local
        "dossier_cache": u"",
        "placement": "Origin",          # Origin | Shared | Centered
        "existant": "maj",              # maj | ajouter | ignorer
        "epingler": True,
        "relatif": False,
        "workset": True,
        "workset_modele": u"LNK_IFC_{nom}",
        "vue3d": True,
        "aller_vue": True,
        "dossier_sortie": u"",
        "ouvrir_apres": False,
        "analyse_auto": True,
        "dernier_dossier": u"",
    }

    def charger_prefs():
        p = dict(DEFAUTS)
        try:
            if os.path.isfile(_PREFS_FILE):
                with io.open(_PREFS_FILE, "r", encoding="utf-8") as f:
                    brut = json.load(f)
                for k in DEFAUTS:
                    if k in brut:
                        p[k] = brut[k]
        except Exception:
            pass
        return p

    def sauver_prefs(p):
        try:
            with io.open(_PREFS_FILE, "w", encoding="utf-8") as f:
                f.write(u"{0}".format(json.dumps(p, ensure_ascii=False,
                                                 indent=2)))
        except Exception:
            pass

    # ======================================================================
    # Utilitaires
    # ======================================================================
    def do_events(dispatcher):
        try:
            dispatcher.Invoke(System.Action(lambda: None),
                              DispatcherPriority.Background)
        except Exception:
            pass

    def id_int(eid):
        try:
            return int(eid.Value)
        except AttributeError:
            return int(eid.IntegerValue)

    def nom_element(el):
        try:
            return Element.Name.GetValue(el)
        except Exception:
            try:
                return el.Name
            except Exception:
                return u""

    def nom_sans_ext(chemin):
        base = os.path.basename(chemin)
        for ext in (".ifczip", ".ifcxml", ".ifc"):
            if base.lower().endswith(ext):
                return base[:-len(ext)]
        return os.path.splitext(base)[0]

    def cle_fichier(nom):
        """Cle de comparaison : 'Mur.ifc.RVT' et 'Mur.ifc' -> 'mur.ifc'."""
        b = os.path.basename(nom or u"").strip().lower()
        if b.endswith(".rvt"):
            b = b[:-4]
        return b

    def fmt_mo(octets):
        return u"{0:.1f} Mo".format(octets / 1048576.0)

    def nom_valide(nom):
        for c in u'\\/:*?"<>|{}[];~`':
            nom = nom.replace(c, u"_")
        return nom.strip() or u"IFC"

    class Avaleur(IFailuresPreprocessor):
        """Efface les avertissements pour qu'aucune boite ne bloque le lot."""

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

    def demarrer(nom):
        t = Transaction(doc, nom)
        t.Start()
        av = Avaleur()
        try:
            fho = t.GetFailureHandlingOptions()
            fho.SetFailuresPreprocessor(av)
            t.SetFailureHandlingOptions(fho)
        except Exception:
            pass
        return t, av

    # ======================================================================
    # Options d'import
    # ======================================================================
    def options_import(reglages, action, cache, journal):
        """IFCImportOptions rempli ; None si la classe est indisponible."""
        if IFCImportOptions is None:
            journal.append(u"IFCImportOptions indisponible : options par "
                           u"defaut de Revit.")
            return None
        opts = IFCImportOptions()
        valeurs = [
            ("Action", getattr(IFCImportAction, action, None)),
            # Lier : toujours Reference, comme la commande "Lier IFC" de Revit
            # qui ne propose pas d'autre intention.
            ("Intent", getattr(IFCImportIntent,
                               "Reference" if action == "Link"
                               else reglages["intention"], None)),
            ("AutoJoin", bool(reglages["auto_join"])),
            ("AutocorrectOffAxisLines", bool(reglages["axes"])),
            ("ForceImport", bool(reglages["forcer"])),
        ]
        if action == "Link" and cache:
            valeurs.append(("RevitLinkFileName", cache))
        appliquees = []
        for nom, valeur in valeurs:
            if valeur is None:
                journal.append(u"Option {0} : valeur inconnue, ignoree.".format(nom))
                continue
            try:
                setattr(opts, nom, valeur)
                appliquees.append(u"{0}={1}".format(nom, valeur))
            except Exception as ex:
                journal.append(u"Option {0} refusee : {1}".format(nom, ex))
        journal.append(u"Options : " + u", ".join(appliquees))
        return opts

    def chemin_cache(chemin, reglages):
        if reglages["cache"] == "local" and reglages["dossier_cache"]:
            return os.path.join(reglages["dossier_cache"],
                                os.path.basename(chemin) + u".RVT")
        return chemin + u".RVT"

    def ouvrir_ifc(chemin, opts):
        if opts is not None:
            d = app.OpenIFCDocument(chemin, opts)
        else:
            d = app.OpenIFCDocument(chemin)
        if d is None:
            raise Exception(u"OpenIFCDocument n'a renvoye aucun document.")
        return d

    def enregistrer_sous(d, cible, journal):
        dossier = os.path.dirname(cible)
        if dossier and not os.path.isdir(dossier):
            os.makedirs(dossier)
        actuel = u""
        try:
            actuel = d.PathName or u""
        except Exception:
            pass
        if actuel and os.path.normcase(os.path.abspath(actuel)) == \
                os.path.normcase(os.path.abspath(cible)):
            journal.append(u"Fichier deja ecrit par l'importeur : " + cible)
            return
        so = SaveAsOptions()
        so.OverwriteExistingFile = True
        d.SaveAs(cible, so)
        journal.append(u"Enregistre : " + cible)

    def generer_cache(chemin, cache, reglages, journal):
        opts = options_import(reglages, "Link", cache, journal)
        t0 = time.time()
        journal.append(u"Etape : ouverture de l'IFC (OpenIFCDocument, Link)")
        d = ouvrir_ifc(chemin, opts)
        journal.append(u"Etape : enregistrement du cache")
        try:
            enregistrer_sous(d, cache, journal)
        finally:
            try:
                d.Close(False)
            except Exception:
                pass
        journal.append(u"Conversion IFC : {0:.0f} s".format(time.time() - t0))

    # ======================================================================
    # Liens existants
    # ======================================================================
    def liens_ifc_existants():
        """{cle_fichier: RevitLinkType} des liens de la maquette."""
        res = {}
        for lt in FilteredElementCollector(doc).OfClass(RevitLinkType):
            cles = [cle_fichier(nom_element(lt))]
            try:
                if ExternalFileUtils.IsExternalFileReference(doc, lt.Id):
                    ref = ExternalFileUtils.GetExternalFileReference(doc, lt.Id)
                    cles.append(cle_fichier(
                        ModelPathUtils.ConvertModelPathToUserVisiblePath(
                            ref.GetAbsolutePath())))
            except Exception:
                pass
            for c in cles:
                if c:
                    res[c] = lt
        return res

    # ======================================================================
    # Sous-projets, vue 3D, rapport
    # ======================================================================
    def sous_projet(nom):
        for ws in FilteredWorksetCollector(doc).OfKind(WorksetKind.UserWorkset):
            if ws.Name == nom:
                return ws, False
        if not WorksetTable.IsWorksetNameUnique(doc, nom):
            return None, False
        return Workset.Create(doc, nom), True

    def placer_sur_sous_projet(inst, reglages, nom_ifc, journal):
        if not (reglages["workset"] and doc.IsWorkshared):
            return
        nom_ws = nom_valide(reglages["workset_modele"].replace(u"{nom}", nom_ifc))
        ws, cree = sous_projet(nom_ws)
        if ws is None:
            journal.append(u"Sous-projet '{0}' : nom refuse.".format(nom_ws))
            return
        p = inst.get_Parameter(BuiltInParameter.ELEM_PARTITION_PARAM)
        if p is not None and not p.IsReadOnly:
            p.Set(ws.Id.IntegerValue)
            journal.append(u"Sous-projet : {0}{1}".format(
                nom_ws, u" (cree)" if cree else u""))
        else:
            journal.append(u"Sous-projet non modifiable sur l'instance.")

    def type_vue_3d():
        for vft in FilteredElementCollector(doc).OfClass(ViewFamilyType):
            if vft.ViewFamily == ViewFamily.ThreeDimensional:
                return vft
        return None

    def creer_vue_3d(inst, nom_ifc, journal):
        vft = type_vue_3d()
        if vft is None:
            journal.append(u"Aucun type de vue 3D : vue non creee.")
            return None
        bb = inst.get_BoundingBox(None)
        v = View3D.CreateIsometric(doc, vft.Id)
        existants = set(nom_element(x) for x in
                        FilteredElementCollector(doc).OfClass(View3D))
        base = nom_valide(u"IFC - " + nom_ifc)
        nom = base
        i = 2
        while nom in existants:
            nom = u"{0} ({1})".format(base, i)
            i += 1
        try:
            v.Name = nom
        except Exception:
            pass
        if bb is not None:
            marge = XYZ(PIED_PAR_METRE, PIED_PAR_METRE, PIED_PAR_METRE)
            bb.Min = bb.Min - marge
            bb.Max = bb.Max + marge
            try:
                v.SetSectionBox(bb)
                v.IsSectionBoxActive = True
            except Exception as ex:
                journal.append(u"Zone de coupe non appliquee : {0}".format(ex))
        journal.append(u"Vue 3D : " + nom)
        return v

    def rapport_lien(inst):
        """[(categorie, nombre)] des elements modele du document lie."""
        ld = None
        try:
            ld = inst.GetLinkDocument()
        except Exception:
            ld = None
        if ld is None:
            return None
        comptes = {}
        for el in FilteredElementCollector(ld).WhereElementIsNotElementType():
            try:
                cat = el.Category
                if cat is None or cat.CategoryType != CategoryType.Model:
                    continue
                comptes[cat.Name] = comptes.get(cat.Name, 0) + 1
            except Exception:
                continue
        lignes = sorted(comptes.items(), key=lambda x: -x[1])
        return lignes

    # ======================================================================
    # Traitement d'un fichier
    # ======================================================================
    def placement_revit(nom):
        return getattr(ImportPlacement, nom, None) or ImportPlacement.Origin

    def creer_lien(chemin, cache, reglages, journal):
        """Type + instance dans une transaction. Retourne l'instance."""
        options_lien = RevitLinkOptions(bool(reglages["relatif"]))
        journal.append(u"Etape : creation du lien dans la maquette")
        t, av = demarrer(u"STR - Import IFC")
        try:
            if hasattr(RevitLinkType, "CreateFromIFC"):
                res = RevitLinkType.CreateFromIFC(doc, chemin, cache, True,
                                                  options_lien)
                journal.append(u"RevitLinkType.CreateFromIFC : {0}".format(
                    res.LoadResult))
            else:
                mp = ModelPathUtils.ConvertUserVisiblePathToModelPath(cache)
                res = RevitLinkType.Create(doc, mp, options_lien)
                journal.append(u"CreateFromIFC absent : lien du RVT cache "
                               u"({0}).".format(res.LoadResult))
            type_id = res.ElementId
            if type_id is None or type_id == ElementId.InvalidElementId:
                raise Exception(u"Lien refuse par Revit : {0}".format(
                    res.LoadResult))

            inst = None
            demande = reglages["placement"]
            try:
                inst = RevitLinkInstance.Create(doc, type_id,
                                                placement_revit(demande))
            except Exception as ex:
                if demande == "Origin":
                    raise
                journal.append(u"Position '{0}' impossible ({1}) : origine "
                               u"interne utilisee.".format(demande, ex))
                inst = RevitLinkInstance.Create(doc, type_id,
                                                ImportPlacement.Origin)
            journal.append(u"Position : " + (demande if inst else u"-"))

            if reglages["epingler"]:
                try:
                    inst.Pinned = True
                except Exception:
                    pass
            placer_sur_sous_projet(inst, reglages, nom_sans_ext(chemin), journal)
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise
        for m in av.messages[:10]:
            journal.append(u"Revit : " + m)
        return inst

    def mettre_a_jour(lien_type, chemin, cache, reglages, journal):
        """Regenere le cache puis recharge le lien existant."""
        try:
            if RevitLinkType.IsLoaded(doc, lien_type.Id):
                lien_type.Unload(None)
                journal.append(u"Lien decharge avant mise a jour.")
        except Exception as ex:
            journal.append(u"Dechargement : {0}".format(ex))
        reg = dict(reglages)
        reg["forcer"] = True
        generer_cache(chemin, cache, reg, journal)
        res = lien_type.Reload()
        journal.append(u"Rechargement : {0}".format(res.LoadResult))
        for inst in FilteredElementCollector(doc).OfClass(RevitLinkInstance):
            if inst.GetTypeId() == lien_type.Id:
                return inst
        return None

    def traiter_lien(ligne, reglages, existants, journal, etat):
        chemin = ligne._chemin
        cache = chemin_cache(chemin, reglages)
        lien = existants.get(cle_fichier(chemin))
        inst = None
        if lien is not None and reglages["existant"] == "ignorer":
            return u"Ignore (deja lie)"
        if lien is not None and reglages["existant"] == "maj":
            journal.append(u"Deja lie : mise a jour du lien existant.")
            inst = mettre_a_jour(lien, chemin, cache, reglages, journal)
            statut = u"Mis a jour"
        else:
            generer_cache(chemin, cache, reglages, journal)
            inst = creer_lien(chemin, cache, reglages, journal)
            statut = u"Lie"

        if inst is not None:
            if reglages["vue3d"]:
                t, _av = demarrer(u"STR - Import IFC - vue 3D")
                try:
                    v = creer_vue_3d(inst, nom_sans_ext(chemin), journal)
                    t.Commit()
                    if v is not None:
                        etat["vue"] = v
                except Exception as ex:
                    if not t.HasEnded():
                        t.RollBack()
                    journal.append(u"Vue 3D non creee : {0}".format(ex))
            ligne._rapport = rapport_lien(inst)
        return statut

    def traiter_ouvrir(ligne, reglages, journal, etat):
        chemin = ligne._chemin
        dossier = reglages["dossier_sortie"] or os.path.dirname(chemin)
        cible = os.path.join(dossier, nom_valide(nom_sans_ext(chemin)) + u".rvt")
        opts = options_import(reglages, "Open", None, journal)
        t0 = time.time()
        journal.append(u"Etape : ouverture de l'IFC (OpenIFCDocument, Open)")
        d = ouvrir_ifc(chemin, opts)
        try:
            try:
                ligne._rapport = rapport_document(d)
            except Exception:
                ligne._rapport = None
            enregistrer_sous(d, cible, journal)
        finally:
            try:
                d.Close(False)
            except Exception:
                pass
        journal.append(u"Conversion : {0:.0f} s".format(time.time() - t0))
        etat["rvt"].append(cible)
        return u"Converti"

    def rapport_document(d):
        comptes = {}
        for el in FilteredElementCollector(d).WhereElementIsNotElementType():
            try:
                cat = el.Category
                if cat is None or cat.CategoryType != CategoryType.Model:
                    continue
                comptes[cat.Name] = comptes.get(cat.Name, 0) + 1
            except Exception:
                continue
        return sorted(comptes.items(), key=lambda x: -x[1])

    # ======================================================================
    # Ligne de la liste
    # ======================================================================
    class LigneIfc(object):
        def __init__(self, chemin):
            self._chemin = chemin
            self._analyse = None
            self._journal = []
            self._rapport = None
            self._detail_erreur = u""
            self._message_erreur = u""
            self.Nom = os.path.basename(chemin)
            try:
                self.Taille = fmt_mo(os.path.getsize(chemin))
            except Exception:
                self.Taille = u"-"
            self.Schema = u""
            self.Logiciel = u""
            self.Alertes = u""
            self.Statut = u"A analyser"

        def appliquer_analyse(self, r):
            self._analyse = r
            schema, logiciel, nb = str_ifc_analyse.resume_court(r)
            self.Schema = schema
            self.Logiciel = logiciel
            if r.get("erreur") and not r.get("analyse"):
                self.Alertes = u"-"
            else:
                self.Alertes = u"{0} point(s)".format(nb) if nb else u"OK"

    # ======================================================================
    # Fenetre (XAML ASCII : libelles accentues poses par le code)
    # ======================================================================
    XAML = """<Window
        xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Import IFC" Width="1180" Height="800" MinWidth="960" MinHeight="620"
        WindowStartupLocation="CenterScreen" Background="White"
        ResizeMode="CanResize" AllowDrop="True">
      <Grid>
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" Background="#2F6496" Padding="14,9">
          <TextBlock x:Name="lbl_titre" FontSize="13" FontWeight="SemiBold" Foreground="White"/>
        </Border>

        <Border Grid.Row="1" Background="#F0F6FF" BorderBrush="#C0D0E0"
                BorderThickness="0,0,0,1" Padding="10,6">
          <DockPanel LastChildFill="True">
            <StackPanel Orientation="Horizontal" DockPanel.Dock="Left">
              <Button x:Name="btn_fichiers" Height="26" Padding="10,0" FontSize="11"
                      Background="#3498DB" Foreground="White" BorderThickness="0" Margin="0,0,6,0"/>
              <Button x:Name="btn_dossier" Height="26" Padding="10,0" FontSize="11"
                      Background="#3498DB" Foreground="White" BorderThickness="0" Margin="0,0,12,0"/>
              <Button x:Name="btn_analyser" Height="26" Padding="10,0" FontSize="11"
                      Background="#E0E0E0" BorderThickness="0" Margin="0,0,6,0"/>
              <Button x:Name="btn_retirer" Height="26" Padding="10,0" FontSize="11"
                      Background="#E0E0E0" BorderThickness="0" Margin="0,0,6,0"/>
              <Button x:Name="btn_vider" Height="26" Padding="10,0" FontSize="11"
                      Background="#E0E0E0" BorderThickness="0" Margin="0,0,6,0"/>
              <Button x:Name="btn_copier" Height="26" Padding="10,0" FontSize="11"
                      Background="#E0E0E0" BorderThickness="0" Margin="0,0,6,0"/>
            </StackPanel>
            <TextBlock x:Name="lbl_aide" FontSize="10" Foreground="#888888"
                       VerticalAlignment="Center" HorizontalAlignment="Right"/>
          </DockPanel>
        </Border>

        <Grid Grid.Row="2" Margin="8">
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="3*"/>
            <ColumnDefinition Width="6"/>
            <ColumnDefinition Width="2*"/>
          </Grid.ColumnDefinitions>
          <DataGrid x:Name="dg" Grid.Column="0"
                    AutoGenerateColumns="False" IsReadOnly="True"
                    AlternatingRowBackground="#E8F0FA" RowBackground="White"
                    GridLinesVisibility="Horizontal" BorderBrush="#C0D0E0" BorderThickness="1"
                    HeadersVisibility="Column" CanUserResizeColumns="True"
                    CanUserSortColumns="True" FontSize="11" SelectionMode="Extended">
            <DataGrid.ColumnHeaderStyle>
              <Style TargetType="DataGridColumnHeader">
                <Setter Property="Background" Value="#D0E4F7"/>
                <Setter Property="FontWeight" Value="SemiBold"/>
                <Setter Property="Padding" Value="6,3"/>
              </Style>
            </DataGrid.ColumnHeaderStyle>
            <DataGrid.Columns>
              <DataGridTextColumn x:Name="col_nom" Binding="{Binding Nom}" Width="*"/>
              <DataGridTextColumn x:Name="col_taille" Binding="{Binding Taille}" Width="70"/>
              <DataGridTextColumn x:Name="col_schema" Binding="{Binding Schema}" Width="70"/>
              <DataGridTextColumn x:Name="col_logiciel" Binding="{Binding Logiciel}" Width="150"/>
              <DataGridTextColumn x:Name="col_alertes" Binding="{Binding Alertes}" Width="75"/>
              <DataGridTextColumn x:Name="col_statut" Binding="{Binding Statut}" Width="110"/>
            </DataGrid.Columns>
          </DataGrid>
          <GridSplitter Grid.Column="1" Width="6" HorizontalAlignment="Stretch" Background="White"/>
          <TextBox x:Name="txt_detail" Grid.Column="2" IsReadOnly="True"
                   FontFamily="Consolas" FontSize="11" TextWrapping="NoWrap"
                   VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Auto"
                   BorderBrush="#C0D0E0" Background="#FAFCFF" Padding="6"/>
        </Grid>

        <Grid Grid.Row="3" Margin="8,0,8,8">
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="8"/>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="8"/>
            <ColumnDefinition Width="*"/>
          </Grid.ColumnDefinitions>

          <Border Grid.Column="0" BorderBrush="#C0D0E0" BorderThickness="1"
                  Background="#FAFCFF" Padding="10,6">
            <StackPanel>
              <TextBlock x:Name="hdr_mode" FontSize="11" FontWeight="SemiBold"
                         Foreground="#2F6496" Margin="0,0,0,4"/>
              <RadioButton x:Name="rb_lier" GroupName="mode" FontSize="11" Margin="0,2"/>
              <RadioButton x:Name="rb_ouvrir" GroupName="mode" FontSize="11" Margin="0,2,0,6"/>
              <TextBlock x:Name="lbl_intention" FontSize="11" Margin="0,2"/>
              <ComboBox x:Name="cb_intention" FontSize="11" Margin="0,0,0,4"/>
              <CheckBox x:Name="chk_autojoin" FontSize="11" Margin="0,2"/>
              <CheckBox x:Name="chk_axes" FontSize="11" Margin="0,2"/>
              <CheckBox x:Name="chk_forcer" FontSize="11" Margin="0,2"/>
              <CheckBox x:Name="chk_analyse" FontSize="11" Margin="0,2"/>
            </StackPanel>
          </Border>

          <Border x:Name="pnl_lien" Grid.Column="2" BorderBrush="#C0D0E0" BorderThickness="1"
                  Background="#FAFCFF" Padding="10,6">
            <StackPanel>
              <TextBlock x:Name="hdr_lien" FontSize="11" FontWeight="SemiBold"
                         Foreground="#2F6496" Margin="0,0,0,4"/>
              <TextBlock x:Name="lbl_placement" FontSize="11" Margin="0,2"/>
              <ComboBox x:Name="cb_placement" FontSize="11" Margin="0,0,0,4"/>
              <TextBlock x:Name="lbl_existant" FontSize="11" Margin="0,2"/>
              <ComboBox x:Name="cb_existant" FontSize="11" Margin="0,0,0,4"/>
              <CheckBox x:Name="chk_epingler" FontSize="11" Margin="0,2"/>
              <CheckBox x:Name="chk_relatif" FontSize="11" Margin="0,2"/>
              <DockPanel Margin="0,2">
                <CheckBox x:Name="chk_workset" FontSize="11" VerticalAlignment="Center"
                          DockPanel.Dock="Left" Margin="0,0,6,0"/>
                <TextBox x:Name="txt_workset" Height="22" FontSize="11" Padding="3,1"
                         BorderBrush="#AAAAAA" VerticalContentAlignment="Center"/>
              </DockPanel>
              <CheckBox x:Name="chk_vue3d" FontSize="11" Margin="0,2"/>
              <CheckBox x:Name="chk_aller_vue" FontSize="11" Margin="18,2,0,2"/>
            </StackPanel>
          </Border>

          <Border Grid.Column="4" BorderBrush="#C0D0E0" BorderThickness="1"
                  Background="#FAFCFF" Padding="10,6">
            <StackPanel>
              <TextBlock x:Name="hdr_fichiers" FontSize="11" FontWeight="SemiBold"
                         Foreground="#2F6496" Margin="0,0,0,4"/>
              <StackPanel x:Name="pnl_cache">
                <TextBlock x:Name="lbl_cache" FontSize="11" Margin="0,2"/>
                <ComboBox x:Name="cb_cache" FontSize="11" Margin="0,0,0,4"/>
                <DockPanel Margin="0,0,0,6">
                  <Button x:Name="btn_cache" DockPanel.Dock="Right" Height="22" Padding="8,0"
                          FontSize="11" Background="#3498DB" Foreground="White"
                          BorderThickness="0" Margin="4,0,0,0"/>
                  <TextBox x:Name="txt_cache" Height="22" FontSize="11" Padding="3,1"
                           IsReadOnly="True" BorderBrush="#AAAAAA" VerticalContentAlignment="Center"/>
                </DockPanel>
              </StackPanel>
              <StackPanel x:Name="pnl_ouvrir">
                <TextBlock x:Name="lbl_sortie" FontSize="11" Margin="0,2"/>
                <DockPanel Margin="0,0,0,4">
                  <Button x:Name="btn_sortie" DockPanel.Dock="Right" Height="22" Padding="8,0"
                          FontSize="11" Background="#3498DB" Foreground="White"
                          BorderThickness="0" Margin="4,0,0,0"/>
                  <TextBox x:Name="txt_sortie" Height="22" FontSize="11" Padding="3,1"
                           IsReadOnly="True" BorderBrush="#AAAAAA" VerticalContentAlignment="Center"/>
                </DockPanel>
                <CheckBox x:Name="chk_ouvrir_apres" FontSize="11" Margin="0,2"/>
              </StackPanel>
              <TextBlock x:Name="lbl_info_doc" FontSize="10" Foreground="#666666"
                         TextWrapping="Wrap" Margin="0,6,0,0"/>
            </StackPanel>
          </Border>
        </Grid>

        <Border Grid.Row="4" Background="#F0F6FF" BorderBrush="#C0D0E0"
                BorderThickness="0,1,0,0" Padding="10,6">
          <DockPanel>
            <Button x:Name="btn_stop" DockPanel.Dock="Right" Height="22" Padding="10,0"
                    FontSize="11" Background="#E0E0E0" BorderThickness="0"
                    Margin="8,0,0,0" IsEnabled="False"/>
            <StackPanel>
              <TextBlock x:Name="lbl_prog" FontSize="11" Foreground="#2F6496" Margin="0,0,0,4"/>
              <ProgressBar x:Name="pb" Height="10" Minimum="0" Maximum="100" Value="0"
                           Background="#E0E0E0" Foreground="#2ECC71"/>
            </StackPanel>
          </DockPanel>
        </Border>

        <Border Grid.Row="5" BorderThickness="0,1,0,0" BorderBrush="#C0D0E0"
                Background="#F5F5F5" Padding="0,6">
          <Grid>
            <TextBlock x:Name="lbl_footer" FontSize="10" Foreground="#888888"
                       VerticalAlignment="Center" Margin="10,0,0,0"/>
            <StackPanel HorizontalAlignment="Right" Orientation="Horizontal" Margin="0,0,10,0">
              <Button x:Name="btn_importer" Width="130" Height="28"
                      Background="#2ECC71" Foreground="White" FontWeight="SemiBold"
                      BorderThickness="0" Margin="0,0,6,0"/>
              <Button x:Name="btn_fermer" Width="90" Height="28"
                      Background="#E74C3C" Foreground="White" FontWeight="SemiBold"
                      BorderThickness="0"/>
            </StackPanel>
          </Grid>
        </Border>
      </Grid>
    </Window>"""

    # ======================================================================
    # Fenetre : logique
    # ======================================================================
    def remplir_combo(cb, items, valeur):
        from System.Windows.Controls import ComboBoxItem
        cb.Items.Clear()
        index = 0
        for i, (libelle, tag) in enumerate(items):
            it = ComboBoxItem()
            it.Content = libelle
            it.Tag = tag
            cb.Items.Add(it)
            if tag == valeur:
                index = i
        if cb.Items.Count:
            cb.SelectedIndex = index

    def valeur_combo(cb, defaut):
        it = cb.SelectedItem
        return it.Tag if it is not None else defaut

    def selectionner(cb, tag):
        for i in range(cb.Items.Count):
            if cb.Items[i].Tag == tag:
                cb.SelectedIndex = i
                return

    def choisir_dossier(initial, description):
        dlg = FolderBrowserDialog()
        dlg.Description = description
        if initial and os.path.isdir(initial):
            dlg.SelectedPath = initial
        if dlg.ShowDialog() == WFDialogResult.OK:
            return dlg.SelectedPath
        return None

    def main():
        prefs = charger_prefs()
        lignes = []
        etat = {"stop": False, "occupe": False, "vue": None, "rvt": []}

        flux = System.IO.MemoryStream(System.Text.Encoding.UTF8.GetBytes(XAML))
        win = System.Windows.Markup.XamlReader.Load(flux)
        F = win.FindName

        win.Title = TOOL_NAME
        F("lbl_titre").Text = u"Import IFC  |  {0}  |  Revit {1}".format(
            doc.Title, app.VersionNumber)
        F("lbl_footer").Text = _FOOTER
        F("lbl_aide").Text = (u"Glisser-déposer des IFC dans la fenêtre  |  "
                              u"Ctrl/Maj pour une sélection multiple")
        F("btn_fichiers").Content = u"Ajouter des fichiers..."
        F("btn_dossier").Content = u"Ajouter un dossier..."
        F("btn_analyser").Content = u"Analyser"
        F("btn_analyser").ToolTip = u"Relit les fichiers sélectionnés (tous si aucun)."
        F("btn_retirer").Content = u"Retirer"
        F("btn_vider").Content = u"Vider"
        F("btn_copier").Content = u"Copier le rapport"
        F("btn_copier").ToolTip = u"Copie le détail du fichier sélectionné dans le presse-papiers."
        F("btn_stop").Content = u"Interrompre"
        F("btn_importer").Content = u"Importer"
        F("btn_fermer").Content = u"Fermer"

        F("col_nom").Header = u"Fichier"
        F("col_taille").Header = u"Taille"
        F("col_schema").Header = u"Schéma"
        F("col_logiciel").Header = u"Logiciel"
        F("col_alertes").Header = u"Contrôle"
        F("col_statut").Header = u"Statut"

        F("hdr_mode").Text = u"MODE ET IMPORT"
        F("rb_lier").Content = u"Lier dans la maquette active"
        F("rb_ouvrir").Content = u"Convertir en fichier .rvt"
        F("lbl_intention").Text = u"Intention d'import :"
        remplir_combo(F("cb_intention"), [
            (u"Référence (DirectShape, recommandé)", "Reference"),
            (u"Paramétrique (import natif hérité)", "Parametric"),
        ], prefs["intention"])
        F("cb_intention").ToolTip = (
            u"Référence : géométrie fidèle, non éditable, import rapide.\n"
            u"Paramétrique : tente de recréer des objets Revit ; comportement "
            u"variable selon la version de Revit, à tester.\n"
            u"En mode Lier, Revit lie toujours en Référence.")
        F("chk_autojoin").Content = u"Joindre automatiquement les éléments"
        F("chk_axes").Content = u"Corriger les lignes légèrement hors axe"
        F("chk_forcer").Content = u"Forcer la réimportation (ignorer le cache)"
        F("chk_analyse").Content = u"Analyser les fichiers à l'ajout"

        F("hdr_lien").Text = u"LIEN"
        F("lbl_placement").Text = u"Positionnement :"
        placements = [(u"Origine interne à origine interne", "Origin"),
                      (u"Coordonnées partagées", "Shared"),
                      (u"Centre à centre", "Centered")]
        placements = [p for p in placements
                      if getattr(ImportPlacement, p[1], None) is not None]
        remplir_combo(F("cb_placement"), placements, prefs["placement"])
        F("cb_placement").ToolTip = (
            u"Coordonnées partagées : si l'IFC n'en porte pas, l'outil se "
            u"replie sur l'origine interne et le note dans le journal.")
        F("lbl_existant").Text = u"Si l'IFC est déjà lié :"
        remplir_combo(F("cb_existant"), [
            (u"Mettre à jour le lien existant", "maj"),
            (u"Ajouter une nouvelle instance", "ajouter"),
            (u"Ignorer le fichier", "ignorer"),
        ], prefs["existant"])
        F("chk_epingler").Content = u"Épingler le lien"
        F("chk_relatif").Content = u"Chemin relatif"
        F("chk_workset").Content = u"Sous-projet :"
        F("txt_workset").ToolTip = (u"{nom} est remplacé par le nom du fichier. "
                                    u"Le sous-projet est créé s'il n'existe pas.")
        F("chk_vue3d").Content = u"Créer une vue 3D cadrée sur le lien"
        F("chk_aller_vue").Content = u"Ouvrir cette vue en fin d'import"

        F("hdr_fichiers").Text = u"FICHIERS"
        F("lbl_cache").Text = u"Cache .ifc.RVT créé par Revit :"
        remplir_combo(F("cb_cache"), [
            (u"À côté du fichier IFC (comme Revit)", "ifc"),
            (u"Dans un dossier choisi", "local"),
        ], prefs["cache"])
        F("cb_cache").ToolTip = (
            u"Un dossier local évite les erreurs quand l'IFC est sur un "
            u"partage en lecture seule ou sur ACC.")
        F("btn_cache").Content = u"..."
        F("lbl_sortie").Text = u"Dossier des .rvt (vide = dossier de l'IFC) :"
        F("btn_sortie").Content = u"..."
        F("chk_ouvrir_apres").Content = u"Ouvrir le .rvt après conversion (1 fichier)"

        # Valeurs memorisees
        F("rb_lier").IsChecked = prefs["mode"] == "lier"
        F("rb_ouvrir").IsChecked = prefs["mode"] != "lier"
        F("chk_autojoin").IsChecked = bool(prefs["auto_join"])
        F("chk_axes").IsChecked = bool(prefs["axes"])
        F("chk_forcer").IsChecked = bool(prefs["forcer"])
        F("chk_analyse").IsChecked = bool(prefs["analyse_auto"])
        F("chk_epingler").IsChecked = bool(prefs["epingler"])
        F("chk_relatif").IsChecked = bool(prefs["relatif"])
        F("chk_workset").IsChecked = bool(prefs["workset"])
        F("txt_workset").Text = prefs["workset_modele"] or DEFAUTS["workset_modele"]
        F("chk_vue3d").IsChecked = bool(prefs["vue3d"])
        F("chk_aller_vue").IsChecked = bool(prefs["aller_vue"])
        F("txt_cache").Text = prefs["dossier_cache"] or u""
        F("txt_sortie").Text = prefs["dossier_sortie"] or u""
        F("chk_ouvrir_apres").IsChecked = bool(prefs["ouvrir_apres"])

        # Contraintes du document actif
        infos = []
        if doc.IsFamilyDocument:
            F("rb_lier").IsEnabled = False
            F("rb_lier").IsChecked = False
            F("rb_ouvrir").IsChecked = True
            infos.append(u"Document famille : liaison impossible, conversion seule.")
        if not doc.IsWorkshared:
            F("chk_workset").IsEnabled = False
            F("txt_workset").IsEnabled = False
            infos.append(u"Maquette non partagée : pas de sous-projet.")
        if IFCImportOptions is None:
            infos.append(u"Options d'import IFC indisponibles : réglages par "
                         u"défaut de Revit.")
        F("lbl_info_doc").Text = u"\n".join(infos)

        dg = F("dg")
        txt_detail = F("txt_detail")
        pb = F("pb")
        lbl_prog = F("lbl_prog")

        # ---------------------------------------------------------------
        def lire_reglages():
            return {
                "mode": "lier" if F("rb_lier").IsChecked else "ouvrir",
                "intention": (etat.get("intention_ouvrir") or "Reference")
                             if F("rb_lier").IsChecked else
                             valeur_combo(F("cb_intention"), "Reference"),
                "auto_join": bool(F("chk_autojoin").IsChecked),
                "axes": bool(F("chk_axes").IsChecked),
                "forcer": bool(F("chk_forcer").IsChecked),
                "cache": valeur_combo(F("cb_cache"), "ifc"),
                "dossier_cache": F("txt_cache").Text.strip(),
                "placement": valeur_combo(F("cb_placement"), "Origin"),
                "existant": valeur_combo(F("cb_existant"), "maj"),
                "epingler": bool(F("chk_epingler").IsChecked),
                "relatif": bool(F("chk_relatif").IsChecked),
                "workset": bool(F("chk_workset").IsChecked),
                "workset_modele": F("txt_workset").Text.strip()
                                  or DEFAUTS["workset_modele"],
                "vue3d": bool(F("chk_vue3d").IsChecked),
                "aller_vue": bool(F("chk_aller_vue").IsChecked),
                "dossier_sortie": F("txt_sortie").Text.strip(),
                "ouvrir_apres": bool(F("chk_ouvrir_apres").IsChecked),
                "analyse_auto": bool(F("chk_analyse").IsChecked),
                "dernier_dossier": prefs.get("dernier_dossier", u""),
            }

        def memoriser():
            prefs.update(lire_reglages())
            sauver_prefs(prefs)

        def maj_mode(*_args):
            lier = bool(F("rb_lier").IsChecked)
            F("pnl_lien").IsEnabled = lier
            F("pnl_cache").Visibility = Visibility.Visible if lier else Visibility.Collapsed
            F("pnl_ouvrir").Visibility = Visibility.Collapsed if lier else Visibility.Visible
            local = valeur_combo(F("cb_cache"), "ifc") == "local"
            F("txt_cache").IsEnabled = local
            F("btn_cache").IsEnabled = local
            F("chk_aller_vue").IsEnabled = bool(F("chk_vue3d").IsChecked)
            F("btn_importer").Content = u"Lier" if lier else u"Convertir"
            # Un lien IFC est toujours en Reference (comme "Lier IFC" de Revit).
            # Le choix fait pour la conversion est garde et rendu au retour.
            if lier != etat.get("mode_lier"):
                if lier:
                    etat["intention_ouvrir"] = valeur_combo(F("cb_intention"),
                                                            "Reference")
                    selectionner(F("cb_intention"), "Reference")
                elif etat.get("intention_ouvrir"):
                    selectionner(F("cb_intention"), etat["intention_ouvrir"])
                etat["mode_lier"] = lier
            F("cb_intention").IsEnabled = not lier

        def rafraichir():
            try:
                dg.Items.Refresh()
            except Exception:
                dg.ItemsSource = None
                dg.ItemsSource = lignes
            n = len(lignes)
            F("btn_importer").IsEnabled = n > 0 and not etat["occupe"]
            if not etat["occupe"]:
                lbl_prog.Text = u"{0} fichier(s) dans la liste".format(n)

        def afficher_detail(*_args):
            sel = dg.SelectedItem
            if sel is None:
                txt_detail.Text = (u"Ajoutez des fichiers IFC, puis sélectionnez "
                                   u"une ligne pour voir son analyse.")
                return
            parts = []
            if sel._analyse is not None:
                parts.append(str_ifc_analyse.rapport_texte(sel._analyse))
            else:
                parts.append(sel.Nom + u"\n(pas encore analysé)")
            parts.append(u"\nChemin : " + sel._chemin)
            if sel._rapport is not None:
                parts.append(u"\nRÉSULTAT DANS REVIT (catégories modèle)")
                total = 0
                for cat, nb in sel._rapport[:40]:
                    parts.append(u"  {0:>8}  {1}".format(nb, cat))
                    total += nb
                parts.append(u"  {0:>8}  TOTAL".format(total))
            if sel._journal:
                parts.append(u"\nJOURNAL")
                parts.extend(u"  " + j for j in sel._journal)
            if sel._detail_erreur:
                parts.append(u"\nERREUR\n" + sel._detail_erreur)
            txt_detail.Text = u"\n".join(parts)

        def occupe(oui):
            etat["occupe"] = oui
            for nom in ("btn_fichiers", "btn_dossier", "btn_analyser",
                        "btn_retirer", "btn_vider", "btn_importer", "btn_fermer"):
                F(nom).IsEnabled = not oui
            F("btn_stop").IsEnabled = oui
            if not oui:
                rafraichir()

        def analyser_lignes(cibles):
            if not cibles:
                return
            etat["stop"] = False
            occupe(True)
            try:
                for i, ligne in enumerate(cibles):
                    if etat["stop"]:
                        break
                    ligne.Statut = u"Analyse..."
                    rafraichir()

                    def prog(lus, total, _i=i, _n=len(cibles), _nom=ligne.Nom):
                        pct = (100.0 * lus / total) if total else 0.0
                        pb.Value = min(100.0, pct)
                        lbl_prog.Text = u"Analyse [{0}/{1}] {2}  -  {3:.0f} %".format(
                            _i + 1, _n, _nom, pct)
                        do_events(win.Dispatcher)
                        return not etat["stop"]

                    prog(0, 1)
                    r = str_ifc_analyse.analyser(ligne._chemin, prog)
                    ligne.appliquer_analyse(r)
                    ligne.Statut = statut_initial(ligne)
                    rafraichir()
                    do_events(win.Dispatcher)
            finally:
                pb.Value = 0
                occupe(False)
                afficher_detail()

        def statut_initial(ligne):
            if F("rb_lier").IsChecked and \
                    cle_fichier(ligne._chemin) in liens_ifc_existants():
                return u"Déjà lié"
            return u"Prêt"

        def ajouter(chemins):
            connus = set(os.path.normcase(l._chemin) for l in lignes)
            nouvelles = []
            for c in chemins:
                if not c.lower().endswith(EXTENSIONS):
                    continue
                if os.path.normcase(c) in connus or not os.path.isfile(c):
                    continue
                connus.add(os.path.normcase(c))
                ligne = LigneIfc(c)
                lignes.append(ligne)
                nouvelles.append(ligne)
            if not nouvelles:
                return
            existants = liens_ifc_existants() if not doc.IsFamilyDocument else {}
            for l in nouvelles:
                if cle_fichier(l._chemin) in existants:
                    l.Statut = u"Déjà lié"
            dg.ItemsSource = lignes
            rafraichir()
            dg.SelectedItem = nouvelles[0]
            if F("chk_analyse").IsChecked:
                analyser_lignes(nouvelles)

        # ---------------------------------------------------------------
        def on_fichiers(s, e):
            dlg = OpenFileDialog()
            dlg.Title = u"Fichiers IFC à importer"
            dlg.Filter = (u"Fichiers IFC (*.ifc;*.ifczip;*.ifcxml)|"
                          u"*.ifc;*.ifczip;*.ifcxml|Tous les fichiers (*.*)|*.*")
            dlg.Multiselect = True
            if prefs.get("dernier_dossier") and os.path.isdir(prefs["dernier_dossier"]):
                dlg.InitialDirectory = prefs["dernier_dossier"]
            if dlg.ShowDialog(win):
                noms = list(dlg.FileNames)
                if noms:
                    prefs["dernier_dossier"] = os.path.dirname(noms[0])
                    memoriser()
                ajouter(noms)

        def on_dossier(s, e):
            d = choisir_dossier(prefs.get("dernier_dossier"),
                                u"Dossier contenant les fichiers IFC")
            if not d:
                return
            prefs["dernier_dossier"] = d
            memoriser()
            directs = [os.path.join(d, f) for f in sorted(os.listdir(d))]
            sous = []
            for racine, _dirs, fichiers in os.walk(d):
                if os.path.normcase(racine) == os.path.normcase(d):
                    continue
                sous.extend(os.path.join(racine, f) for f in sorted(fichiers)
                            if f.lower().endswith(EXTENSIONS))
            if sous:
                rep = MessageBox.Show(
                    u"{0} fichier(s) IFC dans les sous-dossiers.\n\n"
                    u"Les inclure ?".format(len(sous)),
                    TOOL_NAME, MessageBoxButton.YesNo, MessageBoxImage.Question)
                if rep == MessageBoxResult.Yes:
                    directs.extend(sous)
            ajouter(directs)

        def on_drop(s, e):
            try:
                if e.Data.GetDataPresent(DataFormats.FileDrop):
                    chemins = []
                    for p in e.Data.GetData(DataFormats.FileDrop):
                        if os.path.isdir(p):
                            chemins.extend(os.path.join(p, f) for f in
                                           sorted(os.listdir(p)))
                        else:
                            chemins.append(p)
                    ajouter(chemins)
            except Exception as ex:
                lbl_prog.Text = u"Dépôt refusé : {0}".format(ex)

        def selection():
            return [x for x in dg.SelectedItems]

        def on_analyser(s, e):
            analyser_lignes(selection() or list(lignes))

        def on_retirer(s, e):
            for x in selection():
                if x in lignes:
                    lignes.remove(x)
            rafraichir()
            afficher_detail()

        def on_vider(s, e):
            del lignes[:]
            rafraichir()
            afficher_detail()

        def on_copier(s, e):
            if txt_detail.Text:
                try:
                    Clipboard.SetText(txt_detail.Text)
                    lbl_prog.Text = u"Rapport copié dans le presse-papiers."
                except Exception as ex:
                    lbl_prog.Text = u"Copie impossible : {0}".format(ex)

        def on_cache(s, e):
            d = choisir_dossier(F("txt_cache").Text,
                                u"Dossier des fichiers cache .ifc.RVT")
            if d:
                F("txt_cache").Text = d

        def on_sortie(s, e):
            d = choisir_dossier(F("txt_sortie").Text,
                                u"Dossier des fichiers .rvt convertis")
            if d:
                F("txt_sortie").Text = d

        def on_stop(s, e):
            etat["stop"] = True
            lbl_prog.Text = u"Interruption demandée (après le fichier en cours)..."

        def on_importer(s, e):
            reg = lire_reglages()
            if not lignes:
                return
            if reg["mode"] == "lier" and reg["cache"] == "local" and \
                    not reg["dossier_cache"]:
                MessageBox.Show(u"Choisissez le dossier du cache .ifc.RVT.",
                                TOOL_NAME, MessageBoxButton.OK,
                                MessageBoxImage.Warning)
                return
            a_traiter = [l for l in lignes
                         if l.Statut not in (u"Lié", u"Converti", u"Mis à jour")]
            if not a_traiter:
                a_traiter = list(lignes)
            alertes = [l for l in a_traiter if l.Alertes.endswith(u"point(s)")]
            message = u"{0} fichier(s) à {1}.".format(
                len(a_traiter), u"lier" if reg["mode"] == "lier" else u"convertir")
            if alertes:
                message += (u"\n\n{0} fichier(s) avec des points d'attention "
                            u"(voir le détail à droite).".format(len(alertes)))
            message += u"\n\nRevit peut rester figé pendant chaque conversion. Continuer ?"
            if MessageBox.Show(message, TOOL_NAME, MessageBoxButton.OKCancel,
                               MessageBoxImage.Question) != MessageBoxResult.OK:
                return
            memoriser()

            etat["stop"] = False
            occupe(True)
            nb_ok = 0
            nb_err = 0
            t_debut = time.time()
            try:
                existants = liens_ifc_existants() if reg["mode"] == "lier" else {}
                for i, ligne in enumerate(a_traiter):
                    if etat["stop"]:
                        break
                    pb.Value = 100.0 * i / len(a_traiter)
                    lbl_prog.Text = u"[{0}/{1}] {2}  -  conversion IFC en cours, " \
                                    u"Revit peut sembler figé...".format(
                                        i + 1, len(a_traiter), ligne.Nom)
                    ligne.Statut = u"En cours..."
                    ligne._journal = []
                    ligne._detail_erreur = u""
                    dg.SelectedItem = ligne
                    rafraichir()
                    do_events(win.Dispatcher)
                    t0 = time.time()
                    try:
                        if reg["mode"] == "lier":
                            statut = traiter_lien(ligne, reg, existants,
                                                  ligne._journal, etat)
                            existants = liens_ifc_existants()
                        else:
                            statut = traiter_ouvrir(ligne, reg, ligne._journal, etat)
                        ligne.Statut = {u"Lie": u"Lié",
                                        u"Mis a jour": u"Mis à jour",
                                        u"Ignore (deja lie)": u"Ignoré (déjà lié)"
                                        }.get(statut, statut)
                        ligne._journal.append(u"Durée totale : {0:.0f} s".format(
                            time.time() - t0))
                        nb_ok += 1
                    except Exception as ex:
                        ligne.Statut = u"ERREUR"
                        ligne._message_erreur = u"{0}".format(ex)
                        ligne._detail_erreur = u"{0}\n\n{1}".format(
                            ex, traceback.format_exc())
                        nb_err += 1
                    rafraichir()
                    afficher_detail()
                    do_events(win.Dispatcher)
            finally:
                pb.Value = 100
                occupe(False)
            duree = time.time() - t_debut
            lbl_prog.Text = u"Terminé en {0:.0f} s : {1} OK, {2} erreur(s){3}".format(
                duree, nb_ok, nb_err, u" (interrompu)" if etat["stop"] else u"")
            afficher_detail()
            icone = MessageBoxImage.Information if nb_err == 0 else MessageBoxImage.Warning
            texte = u"{0} fichier(s) traité(s), {1} erreur(s).".format(nb_ok, nb_err)
            en_erreur = [l for l in a_traiter if l.Statut == u"ERREUR"]
            for l in en_erreur[:3]:
                etape = [j for j in l._journal if j.startswith(u"Etape")]
                texte += u"\n\n{0}\n  {1}\n  Erreur : {2}".format(
                    l.Nom, etape[-1] if etape else u"(avant la première étape)",
                    l._message_erreur)
            texte += (u"\n\nLe détail complet (journal, trace Python, catégories "
                      u"obtenues) est en bas du panneau de droite ; le bouton "
                      u"\u00ab Copier le rapport \u00bb le copie.")
            MessageBox.Show(texte, TOOL_NAME, MessageBoxButton.OK, icone)

        def on_closing(s, e):
            if etat["occupe"]:
                etat["stop"] = True
                e.Cancel = True
                return
            memoriser()

        # ---------------------------------------------------------------
        F("btn_fichiers").Click += on_fichiers
        F("btn_dossier").Click += on_dossier
        F("btn_analyser").Click += on_analyser
        F("btn_retirer").Click += on_retirer
        F("btn_vider").Click += on_vider
        F("btn_copier").Click += on_copier
        F("btn_cache").Click += on_cache
        F("btn_sortie").Click += on_sortie
        F("btn_stop").Click += on_stop
        F("btn_importer").Click += on_importer
        F("btn_fermer").Click += lambda s, e: win.Close()
        F("rb_lier").Checked += maj_mode
        F("rb_ouvrir").Checked += maj_mode
        F("cb_cache").SelectionChanged += maj_mode
        F("chk_vue3d").Checked += maj_mode
        F("chk_vue3d").Unchecked += maj_mode
        dg.SelectionChanged += afficher_detail
        win.Drop += on_drop
        win.Closing += on_closing

        dg.ItemsSource = lignes
        maj_mode()
        rafraichir()
        afficher_detail()
        win.ShowDialog()

        # Apres fermeture : actions sur l'interface Revit
        reg = prefs
        if etat["vue"] is not None and reg.get("vue3d") and reg.get("aller_vue"):
            try:
                uidoc.RequestViewChange(etat["vue"])
            except Exception:
                pass
        if reg.get("mode") == "ouvrir" and reg.get("ouvrir_apres") and \
                len(etat["rvt"]) == 1:
            try:
                __revit__.OpenAndActivateDocument(etat["rvt"][0])
            except Exception as ex:
                MessageBox.Show(u"Ouverture impossible :\n{0}".format(ex),
                                TOOL_NAME, MessageBoxButton.OK,
                                MessageBoxImage.Warning)

    main()

except Exception as _ex:
    _show_fatal(u"{0} v{1} -- Erreur".format(TOOL_NAME, SCRIPT_VERSION), _ex)
