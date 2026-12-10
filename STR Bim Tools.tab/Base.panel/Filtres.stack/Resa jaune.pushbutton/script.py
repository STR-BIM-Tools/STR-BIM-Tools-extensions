# -*- coding: utf-8 -*-
# =============================================================================
# CONFIG
# =============================================================================
SCRIPT_VERSION = "1.1.1"
SCRIPT_AUTHOR  = "Tony VARIN"
TOOL_NAME      = u"Résa jaune"
FILTER_NAME    = u"STR_RES_H_CIRC/RECT"
YELLOW         = (255, 214, 24)
# =============================================================================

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
    import sys
    from Autodesk.Revit.DB import (
        FilteredElementCollector, ParameterFilterElement,
        OverrideGraphicSettings, Transaction
    )
    from Autodesk.Revit.DB import Color as RvtColor
    from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons

    doc        = __revit__.ActiveUIDocument.Document
    uidoc      = __revit__.ActiveUIDocument
    active_view = uidoc.ActiveView

    # -- Vérification vue --
    if active_view is None or not hasattr(active_view, "GetFilters"):
        td = TaskDialog(TOOL_NAME)
        td.MainContent   = u"La vue active ne supporte pas les filtres de visibilité."
        td.CommonButtons = TaskDialogCommonButtons.Close
        td.Show()
        sys.exit()

    # -- Recherche du filtre dans le projet --
    target_filter = None
    for f in FilteredElementCollector(doc).OfClass(ParameterFilterElement).ToElements():
        if f.Name == FILTER_NAME:
            target_filter = f
            break

    if target_filter is None:
        td = TaskDialog(TOOL_NAME)
        td.MainContent   = u"Filtre introuvable dans le projet :\n« {} »".format(FILTER_NAME)
        td.CommonButtons = TaskDialogCommonButtons.Close
        td.Show()
        sys.exit()

    # -- Construction des overrides --
    ogs = OverrideGraphicSettings()
    ogs.SetProjectionLineColor(RvtColor(YELLOW[0], YELLOW[1], YELLOW[2]))
    try:
        ogs.SetSurfaceForegroundPatternVisible(False)
    except Exception:
        pass
    try:
        ogs.SetSurfaceBackgroundPatternVisible(False)
    except Exception:
        pass

    # -- Application --
    existing_ids = set(int(fid.Value) for fid in active_view.GetFilters())
    already_in_view = int(target_filter.Id.Value) in existing_ids

    t = Transaction(doc, u"STR - Appliquer filtre {}".format(FILTER_NAME))
    t.Start()
    try:
        if not already_in_view:
            active_view.AddFilter(target_filter.Id)
            active_view.SetFilterVisibility(target_filter.Id, True)
        active_view.SetFilterOverrides(target_filter.Id, ogs)
        t.Commit()
    except Exception as ex:
        t.RollBack()
        raise ex

    action = u"ajouté et " if not already_in_view else u""
    td = TaskDialog(TOOL_NAME)
    td.MainContent = (
        u"Filtre « {} » {}appliqué sur la vue « {} ».\n\n"
        u"  • Lignes projection  →  jaune RVB({},{},{})\n"
        u"  • Motifs surface premier plan  →  masqué\n"
        u"  • Motifs surface deuxième plan →  masqué"
    ).format(FILTER_NAME, action, active_view.Name, *YELLOW)
    td.CommonButtons = TaskDialogCommonButtons.Close
    td.Show()

except Exception as _ex:
    _show_fatal(u"{} v{} — Erreur".format(TOOL_NAME, SCRIPT_VERSION), _ex)
