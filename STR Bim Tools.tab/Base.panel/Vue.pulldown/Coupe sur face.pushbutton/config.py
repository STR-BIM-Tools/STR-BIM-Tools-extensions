# -*- coding: utf-8 -*-
# =============================================================================
# CONFIG
# =============================================================================
SCRIPT_VERSION = "1.3.0"
SCRIPT_AUTHOR  = "Tony VARIN"
TOOL_NAME      = "Coupe sur face - Reglages"
# =============================================================================
# Shift+clic sur le bouton "Coupe sur face" : reglage des trois distances de
# la coupe, enregistrees en cm dans prefs.json a cote de script.py (par poste,
# ignore par git). Memes cles, defauts et bornes que script.py.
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
    import os
    import io
    import json

    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    clr.AddReference("WindowsBase")

    import System.Windows as SW
    from System.Windows import Thickness, MessageBox, MessageBoxButton, \
        MessageBoxImage
    from System.Windows.Controls import Grid, StackPanel, Orientation

    import str_ui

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
        txt = json.dumps(data, ensure_ascii=False, indent=2)
        if isinstance(txt, bytes):            # IronPython 2.7 : json rend un str
            txt = txt.decode("utf-8")
        with io.open(_PREFS_FILE, "w", encoding="utf-8") as f:
            f.write(txt)

    def fmt_cm(v):
        return (u"{:g}".format(v)).replace(u".", u",")

    def lire_cm(texte):
        """'5', '5,5' ou '5.5' -> float ; None si invalide ou hors bornes."""
        try:
            v = float(texte.strip().replace(u",", u"."))
        except Exception:
            return None
        if v < 0.0 or v > MAX_CM:
            return None
        return v

    def main():
        prefs = load_prefs()

        win = SW.Window()
        win.Title = u"Coupe sur face — Réglages"
        win.SizeToContent = SW.SizeToContent.WidthAndHeight
        win.ResizeMode = SW.ResizeMode.NoResize
        win.WindowStartupLocation = SW.WindowStartupLocation.CenterScreen
        win.Background = str_ui.couleur("fond")

        root = Grid()
        for h in ("auto", "auto", "auto"):
            root.RowDefinitions.Add(str_ui.rd(h))

        titre = str_ui.barre_titre(u"Coupe sur face  |  Réglages")
        Grid.SetRow(titre, 0)
        root.Children.Add(titre)

        corps = StackPanel()
        corps.Margin = Thickness(14, 10, 14, 6)
        corps.Children.Add(str_ui.section_hdr(u"Distances de la coupe (cm)"))
        gb = str_ui.group_box()
        sp = StackPanel()
        zones = {}
        for cle, libelle, infobulle, defaut in CHAMPS:
            try:
                v = float(prefs.get(cle, defaut))
            except Exception:
                v = defaut
            z = str_ui.zone_texte(80, fmt_cm(v))
            z.ToolTip = infobulle
            ligne = str_ui.ligne_champ(libelle, z, 250)
            ligne.Children.Add(str_ui.texte(u"  cm"))
            ligne.ToolTip = infobulle
            sp.Children.Add(ligne)
            zones[cle] = z
        gb.Child = sp
        corps.Children.Add(gb)
        corps.Children.Add(str_ui.texte(
            u"Valeurs entre 0 et {:g} cm. Défauts : 5 / 5 / 50 cm.".format(
                MAX_CM),
            taille=10, brush=str_ui.couleur("texte_gris")))
        Grid.SetRow(corps, 1)
        root.Children.Add(corps)

        def defauts(s, e):
            for cle, _l, _i, defaut in CHAMPS:
                zones[cle].Text = fmt_cm(defaut)

        def enregistrer(s, e):
            valeurs = {}
            for cle, libelle, _i, _d in CHAMPS:
                v = lire_cm(zones[cle].Text)
                if v is None:
                    MessageBox.Show(
                        u"{} : valeur invalide.\nEntrez un nombre entre 0 et "
                        u"{:g} cm.".format(libelle, MAX_CM),
                        win.Title, MessageBoxButton.OK,
                        MessageBoxImage.Warning)
                    zones[cle].Focus()
                    return
                valeurs[cle] = v
            data = load_prefs()
            data.update(valeurs)
            try:
                save_prefs(data)
            except Exception as ex:
                MessageBox.Show(
                    u"Enregistrement impossible :\n{}".format(ex),
                    win.Title, MessageBoxButton.OK, MessageBoxImage.Error)
                return
            win.Close()

        footer, sp_btns, grid_f = str_ui.make_footer(SCRIPT_VERSION)
        b_def = str_ui.footer_btn(u"Défauts", "secondaire", 90, defauts)
        b_def.Foreground = str_ui.couleur("texte")
        b_ok = str_ui.footer_btn(u"Enregistrer", "appliquer", 110, enregistrer)
        b_ok.Margin = Thickness(6, 0, 0, 0)
        b_ko = str_ui.footer_btn(u"Annuler", "annuler", 90,
                                 lambda s, e: win.Close())
        b_ko.Margin = Thickness(6, 0, 0, 0)
        for b in (b_def, b_ok, b_ko):
            sp_btns.Children.Add(b)
        grid_f.Children.Add(sp_btns)
        footer.MinWidth = 420
        Grid.SetRow(footer, 2)
        root.Children.Add(footer)

        win.Content = root
        win.ShowDialog()

    main()

except Exception as _ex:
    _show_fatal(u"{} v{} — Erreur de chargement".format(
        TOOL_NAME, SCRIPT_VERSION), _ex)
