# -*- coding: utf-8 -*-
# =============================================================================
# str_ifc_analyse.py - Lecture d'un fichier IFC AVANT son import dans Revit.
#
# Lit le fichier texte STEP (ISO 10303-21) ligne par ligne, sans Revit et sans
# bibliotheque externe, et en tire ce qu'il faut savoir avant de lier :
#   - en-tete : schema, logiciel d'origine, auteur, date, vue de definition ;
#   - unite de longueur du projet ;
#   - georeferencement : IfcMapConversion / IfcProjectedCRS (IFC4) et
#     latitude / longitude / altitude de l'IfcSite ;
#   - etages (IfcBuildingStorey) avec leur altitude ;
#   - nombre d'entites par classe IFC ;
#   - alertes : pas de georeferencement, coordonnees LV03, unite imperiale,
#     part de IfcBuildingElementProxy, gros fichier...
#
# Ce module ne depend NI de l'API Revit NI de WPF : il se teste hors Revit.
# Compatible IronPython 2.7 (Revit 2024) et Python 3.
# =============================================================================

import io
import os
import re
import time
import zipfile

try:
    unicode
except NameError:  # Python 3
    unicode = str
    unichr = chr


# Classes "elements de construction" : base du calcul de la part de proxys.
CLASSES_ELEMENTS = set("""
IFCWALL IFCWALLSTANDARDCASE IFCWALLELEMENTEDCASE IFCSLAB IFCSLABSTANDARDCASE
IFCSLABELEMENTEDCASE IFCBEAM IFCBEAMSTANDARDCASE IFCCOLUMN
IFCCOLUMNSTANDARDCASE IFCFOOTING IFCPILE IFCROOF IFCSTAIR IFCSTAIRFLIGHT
IFCRAMP IFCRAMPFLIGHT IFCRAILING IFCDOOR IFCDOORSTANDARDCASE IFCWINDOW
IFCWINDOWSTANDARDCASE IFCCURTAINWALL IFCPLATE IFCPLATESTANDARDCASE IFCMEMBER
IFCMEMBERSTANDARDCASE IFCCOVERING IFCBUILDINGELEMENTPROXY IFCCHIMNEY
IFCSHADINGDEVICE IFCREINFORCINGBAR IFCREINFORCINGMESH IFCTENDON
IFCDISCRETEACCESSORY IFCMECHANICALFASTENER IFCFASTENER IFCFLOWSEGMENT
IFCFLOWFITTING IFCFLOWTERMINAL IFCFLOWCONTROLLER IFCFLOWMOVINGDEVICE
IFCENERGYCONVERSIONDEVICE IFCDISTRIBUTIONCONTROLELEMENT IFCFURNISHINGELEMENT
IFCPIPESEGMENT IFCPIPEFITTING IFCDUCTSEGMENT IFCDUCTFITTING IFCCABLESEGMENT
IFCCABLECARRIERSEGMENT IFCCABLECARRIERFITTING IFCAIRTERMINAL IFCVALVE
IFCFURNITURE IFCSANITARYTERMINAL IFCLIGHTFIXTURE IFCELEMENTASSEMBLY
IFCEARTHWORKSFILL IFCGEOGRAPHICELEMENT IFCBEARING IFCCOURSE IFCDEEPFOUNDATION
""".split())

# Entites dont on lit les arguments (les autres sont seulement comptees).
_A_LIRE = set("""
IFCPROJECT IFCSITE IFCBUILDING IFCBUILDINGSTOREY IFCMAPCONVERSION
IFCPROJECTEDCRS IFCSIUNIT IFCCONVERSIONBASEDUNIT IFCUNITASSIGNMENT
IFCAPPLICATION
""".split())

# Libelles lisibles des classes les plus courantes (affichage seulement).
LIBELLES = {
    "IFCWALL": u"Murs", "IFCWALLSTANDARDCASE": u"Murs (std)",
    "IFCSLAB": u"Dalles", "IFCSLABSTANDARDCASE": u"Dalles (std)",
    "IFCBEAM": u"Poutres", "IFCCOLUMN": u"Poteaux", "IFCFOOTING": u"Fondations",
    "IFCPILE": u"Pieux", "IFCROOF": u"Toitures", "IFCSTAIR": u"Escaliers",
    "IFCSTAIRFLIGHT": u"Volees", "IFCRAMP": u"Rampes", "IFCRAILING": u"Garde-corps",
    "IFCDOOR": u"Portes", "IFCWINDOW": u"Fenetres", "IFCCURTAINWALL": u"Murs-rideaux",
    "IFCPLATE": u"Plaques", "IFCMEMBER": u"Barres", "IFCCOVERING": u"Revetements",
    "IFCBUILDINGELEMENTPROXY": u"Proxys (non classes)",
    "IFCOPENINGELEMENT": u"Ouvertures / reservations",
    "IFCREINFORCINGBAR": u"Barres d'armature", "IFCREINFORCINGMESH": u"Treillis",
    "IFCSPACE": u"Espaces / locaux", "IFCFURNISHINGELEMENT": u"Mobilier",
    "IFCFLOWSEGMENT": u"Troncons (CVSE)", "IFCFLOWFITTING": u"Raccords (CVSE)",
    "IFCFLOWTERMINAL": u"Terminaux (CVSE)", "IFCPIPESEGMENT": u"Tuyaux",
    "IFCDUCTSEGMENT": u"Gaines", "IFCELEMENTASSEMBLY": u"Assemblages",
    "IFCDISCRETEACCESSORY": u"Accessoires", "IFCMECHANICALFASTENER": u"Fixations",
    "IFCBUILDINGSTOREY": u"Etages", "IFCGRID": u"Grilles",
    "IFCANNOTATION": u"Annotations",
}

# Plages de coordonnees suisses (m) : E puis N.
_LV95 = ((2480000.0, 2840000.0), (1070000.0, 1300000.0))
_LV03 = ((480000.0, 840000.0), (70000.0, 300000.0))

_PREFIXES_SI = {
    "EXA": 1e18, "PETA": 1e15, "TERA": 1e12, "GIGA": 1e9, "MEGA": 1e6,
    "KILO": 1e3, "HECTO": 1e2, "DECA": 1e1, "DECI": 1e-1, "CENTI": 1e-2,
    "MILLI": 1e-3, "MICRO": 1e-6, "NANO": 1e-9,
}


# =============================================================================
# Decodage des chaines STEP
# =============================================================================
def decoder_chaine(brut):
    """
    Chaine STEP (sans les apostrophes) -> unicode.
    Gere '' (apostrophe), \\X2\\hhhh..\\X0\\ (UTF-16), \\X4\\, \\X\\hh (latin-1),
    \\S\\c (+128) et \\\\. Le texte non echappe est suppose UTF-8 si possible.
    """
    if brut is None:
        return u""
    s = brut.replace(u"''", u"'")
    if u"\\" not in s:
        return _reparer_utf8(s)
    sortie = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c != u"\\":
            sortie.append(c)
            i += 1
            continue
        if s.startswith(u"\\X2\\", i):
            fin = s.find(u"\\X0\\", i + 4)
            if fin < 0:
                sortie.append(s[i:])
                break
            hexa = s[i + 4:fin]
            for k in range(0, len(hexa) - 3, 4):
                try:
                    sortie.append(unichr(int(hexa[k:k + 4], 16)))
                except ValueError:
                    pass
            i = fin + 4
        elif s.startswith(u"\\X4\\", i):
            fin = s.find(u"\\X0\\", i + 4)
            if fin < 0:
                sortie.append(s[i:])
                break
            hexa = s[i + 4:fin]
            for k in range(0, len(hexa) - 7, 8):
                try:
                    sortie.append(unichr(int(hexa[k:k + 8], 16)))
                except (ValueError, OverflowError):
                    sortie.append(u"?")
            i = fin + 4
        elif s.startswith(u"\\X\\", i) and i + 5 <= n:
            try:
                sortie.append(unichr(int(s[i + 3:i + 5], 16)))
            except ValueError:
                sortie.append(s[i:i + 5])
            i += 5
        elif s.startswith(u"\\S\\", i) and i + 4 <= n:
            sortie.append(unichr(ord(s[i + 3]) + 128))
            i += 4
        elif s.startswith(u"\\\\", i):
            sortie.append(u"\\")
            i += 2
        elif s.startswith(u"\\P", i) and i + 3 <= n and s[i + 3] == u"\\":
            i += 4  # directive de page de code, ignoree
        else:
            sortie.append(c)
            i += 1
    return _reparer_utf8(u"".join(sortie))


def _reparer_utf8(s):
    """Le fichier est lu en latin-1 : recompose l'UTF-8 brut s'il y en a."""
    try:
        if any(ord(ch) > 127 for ch in s):
            return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return s


# =============================================================================
# Decoupage des arguments STEP
# =============================================================================
def decouper_arguments(texte):
    """
    '(a,'b',(#1,#2),.T.,$)' -> ['a', "'b'", ['#1', '#2'], '.T.', '$'].
    Les jetons restent bruts (chaines avec apostrophes, references #n,
    enumerations .X., nombres) ; les listes deviennent des listes Python.
    Les valeurs typees IFCLABEL('x') sont reduites a leur contenu.
    """
    pile = [[]]
    jeton = []
    i = 0
    n = len(texte)
    dans_chaine = False
    while i < n:
        c = texte[i]
        if dans_chaine:
            jeton.append(c)
            if c == u"'":
                if i + 1 < n and texte[i + 1] == u"'":
                    jeton.append(u"'")
                    i += 1
                else:
                    dans_chaine = False
            i += 1
            continue
        if c == u"'":
            dans_chaine = True
            jeton.append(c)
        elif c == u"(":
            if jeton and u"".join(jeton).strip():
                # valeur typee : IFCLABEL('x') -> on garde le contenu seul
                jeton = []
            pile.append([])
        elif c == u")":
            _pousser(pile[-1], jeton)
            jeton = []
            liste = pile.pop()
            if not pile:
                return liste
            pile[-1].append(liste)
        elif c == u",":
            _pousser(pile[-1], jeton)
            jeton = []
        elif c not in u" \t\r\n":
            jeton.append(c)
        i += 1
    _pousser(pile[-1], jeton)
    return pile[0]


def _pousser(liste, jeton):
    if jeton:
        valeur = u"".join(jeton).strip()
        if valeur:
            liste.append(valeur)


def _deplier(args):
    """Le decoupage renvoie [[a, b, c]] pour '(a,b,c)' : on retire le niveau."""
    if len(args) == 1 and isinstance(args[0], list):
        return args[0]
    return args


def _arg(args, index):
    if index < len(args):
        return args[index]
    return None


def texte_step(jeton):
    """Jeton chaine -> unicode, None si $ ou absent."""
    if isinstance(jeton, list):
        jeton = jeton[0] if len(jeton) == 1 else None
    if not jeton or jeton in (u"$", u"*"):
        return None
    if jeton.startswith(u"'") and jeton.endswith(u"'") and len(jeton) >= 2:
        return decoder_chaine(jeton[1:-1])
    return jeton


def nombre_step(jeton):
    if isinstance(jeton, list):
        jeton = jeton[0] if len(jeton) == 1 else None
    if not jeton or jeton in (u"$", u"*"):
        return None
    try:
        return float(jeton)
    except ValueError:
        return None


def enum_step(jeton):
    if not jeton or isinstance(jeton, list):
        return None
    return jeton.strip(u".").upper()


def angle_compose(jeton):
    """IfcCompoundPlaneAngleMeasure (deg, min, s, millioniemes) -> degres."""
    if not isinstance(jeton, list) or not jeton:
        return None
    parts = []
    for v in jeton:
        try:
            parts.append(float(v))
        except (TypeError, ValueError):
            return None
    signe = -1.0 if any(p < 0 for p in parts) else 1.0
    parts = [abs(p) for p in parts] + [0.0, 0.0, 0.0, 0.0]
    return signe * (parts[0] + parts[1] / 60.0 + parts[2] / 3600.0
                    + parts[3] / 3600000000.0)


# =============================================================================
# Lecture du fichier
# =============================================================================
def _lignes_dotnet(chemin):
    """Lecture rapide par StreamReader sous IronPython ; None ailleurs."""
    try:
        import System.IO
        import System.Text
    except ImportError:
        return None

    def gen():
        lecteur = System.IO.StreamReader(
            chemin, System.Text.Encoding.GetEncoding(28591), False, 1 << 20)
        try:
            while True:
                ligne = lecteur.ReadLine()
                if ligne is None:
                    break
                yield ligne
        finally:
            lecteur.Close()
    return gen()


def _lignes_python(chemin):
    with io.open(chemin, "r", encoding="latin-1", newline=None) as f:
        for ligne in f:
            yield ligne.rstrip(u"\r\n")


def _lignes_zip(chemin):
    """Premier .ifc d'une archive .ifcZIP."""
    with zipfile.ZipFile(chemin, "r") as arch:
        membre = None
        for nom in arch.namelist():
            if nom.lower().endswith(".ifc"):
                membre = nom
                break
        if membre is None:
            raise ValueError(u"Aucun fichier .ifc dans l'archive.")
        f = arch.open(membre, "r")
        try:
            reste = b""
            while True:
                bloc = f.read(1 << 20)
                if not bloc:
                    break
                bloc = reste + bloc
                morceaux = bloc.split(b"\n")
                reste = morceaux.pop()
                for m in morceaux:
                    yield m.decode("latin-1").rstrip(u"\r")
            if reste:
                yield reste.decode("latin-1").rstrip(u"\r")
        finally:
            f.close()


def _lignes(chemin):
    ext = os.path.splitext(chemin)[1].lower()
    if ext == ".ifczip":
        return _lignes_zip(chemin)
    gen = _lignes_dotnet(chemin)
    if gen is not None:
        return gen
    return _lignes_python(chemin)


_COMMENTAIRE = re.compile(r"/\*.*?\*/")


def _instructions(lignes):
    """Regroupe les lignes en instructions STEP terminees par ';'."""
    tampon = []
    for ligne in lignes:
        s = ligne.strip()
        if u"/*" in s:
            # commentaires STEP, ex. FILE_NAME(/*name*/'x.ifc',...)
            s = _COMMENTAIRE.sub(u"", s).strip()
        if not s:
            continue
        if not tampon and s.endswith(u";") and s.count(u"'") % 2 == 0:
            yield s, len(ligne) + 1
            continue
        tampon.append(s)
        if s.endswith(u";"):
            bloc = u"".join(tampon)
            if bloc.count(u"'") % 2 == 0:
                tampon = []
                yield bloc, len(bloc) + 1
    if tampon:
        yield u"".join(tampon), 0


# =============================================================================
# Analyse
# =============================================================================
def resultat_vide(chemin):
    return {
        "chemin": chemin,
        "nom": os.path.basename(chemin),
        "octets": _taille(chemin),
        "analyse": False,
        "interrompu": False,
        "erreur": u"",
        "duree": 0.0,
        "schema": u"",
        "vue_definition": u"",
        "nom_fichier": u"",
        "date": u"",
        "auteur": u"",
        "organisation": u"",
        "logiciel": u"",
        "preprocesseur": u"",
        "application": u"",
        "projet": u"",
        "projet_long": u"",
        "phase": u"",
        "site": u"",
        "batiment": u"",
        "unite_longueur": u"",
        "facteur_metre": None,
        "latitude": None,
        "longitude": None,
        "altitude_site": None,
        "map_conversion": None,
        "crs": u"",
        "etages": [],
        "comptes": {},
        "nb_entites": 0,
        "alertes": [],
    }


def _taille(chemin):
    try:
        return os.path.getsize(chemin)
    except OSError:
        return 0


def analyser(chemin, progression=None, pas=50000):
    """
    Analyse complete d'un fichier .ifc ou .ifcZIP. Ne leve jamais d'exception :
    l'erreur eventuelle est dans resultat["erreur"].

    progression(octets_lus, octets_total) est appelee toutes les `pas`
    instructions ; si elle renvoie False, l'analyse s'arrete
    (resultat["interrompu"] = True) avec les comptes partiels.
    """
    r = resultat_vide(chemin)
    debut = time.time()
    ext = os.path.splitext(chemin)[1].lower()
    if ext in (".ifcxml", ".ifcxmlzip"):
        r["erreur"] = u"Analyse non disponible pour le format ifcXML."
        return r

    total = r["octets"]
    lus = 0
    compteur = 0
    comptes = {}
    entites = {}        # id -> (classe, args) pour les entites lues
    unite_assign = None
    dans_donnees = False

    try:
        for instr, longueur in _instructions(_lignes(chemin)):
            lus += longueur
            if not dans_donnees:
                tete = instr[:20].upper()
                if tete.startswith(u"DATA"):
                    dans_donnees = True
                elif tete.startswith(u"FILE_SCHEMA"):
                    _lire_schema(r, instr)
                elif tete.startswith(u"FILE_NAME"):
                    _lire_file_name(r, instr)
                elif tete.startswith(u"FILE_DESCRIPTION"):
                    _lire_description(r, instr)
                continue
            if instr[0] != u"#":
                if instr.upper().startswith(u"ENDSEC"):
                    dans_donnees = False
                continue

            egal = instr.find(u"=")
            par = instr.find(u"(", egal + 1)
            if egal < 0 or par < 0:
                continue
            classe = instr[egal + 1:par].strip().upper()
            comptes[classe] = comptes.get(classe, 0) + 1
            compteur += 1

            if classe in _A_LIRE:
                ident = instr[:egal].strip()
                corps = instr[par:].rstrip(u";").strip()
                args = _deplier(decouper_arguments(corps))
                entites[ident] = (classe, args)
                if classe == "IFCUNITASSIGNMENT":
                    unite_assign = args

            if progression is not None and compteur % pas == 0:
                if progression(lus, total) is False:
                    r["interrompu"] = True
                    break
    except Exception as ex:
        r["erreur"] = u"{0}".format(ex)

    r["comptes"] = comptes
    r["nb_entites"] = compteur
    _exploiter(r, entites, unite_assign)
    r["duree"] = time.time() - debut
    r["analyse"] = not r["erreur"]
    r["alertes"] = alertes(r)
    return r


def _lire_schema(r, instr):
    args = _deplier(decouper_arguments(instr[instr.find(u"("):].rstrip(u";")))
    noms = args[0] if args and isinstance(args[0], list) else args
    r["schema"] = u", ".join(t for t in (texte_step(x) for x in noms) if t)


def _lire_file_name(r, instr):
    a = _deplier(decouper_arguments(instr[instr.find(u"("):].rstrip(u";")))
    r["nom_fichier"] = texte_step(_arg(a, 0)) or u""
    r["date"] = texte_step(_arg(a, 1)) or u""
    r["auteur"] = _joindre(_arg(a, 2))
    r["organisation"] = _joindre(_arg(a, 3))
    r["preprocesseur"] = texte_step(_arg(a, 4)) or u""
    r["logiciel"] = texte_step(_arg(a, 5)) or u""


def _lire_description(r, instr):
    a = _deplier(decouper_arguments(instr[instr.find(u"("):].rstrip(u";")))
    r["vue_definition"] = _joindre(_arg(a, 0))


def _joindre(jeton):
    if isinstance(jeton, list):
        return u", ".join(t for t in (texte_step(x) for x in jeton) if t)
    return texte_step(jeton) or u""


def _exploiter(r, entites, unite_assign):
    """Interprete les entites lues une fois le fichier parcouru."""
    etages = []
    for ident, (classe, a) in entites.items():
        if classe == "IFCPROJECT":
            r["projet"] = texte_step(_arg(a, 2)) or u""
            r["projet_long"] = texte_step(_arg(a, 5)) or u""
            r["phase"] = texte_step(_arg(a, 6)) or u""
        elif classe == "IFCSITE" and not r["site"]:
            r["site"] = texte_step(_arg(a, 2)) or u"(sans nom)"
            r["latitude"] = angle_compose(_arg(a, 9))
            r["longitude"] = angle_compose(_arg(a, 10))
            r["altitude_site"] = nombre_step(_arg(a, 11))
        elif classe == "IFCBUILDING" and not r["batiment"]:
            r["batiment"] = texte_step(_arg(a, 2)) or u"(sans nom)"
        elif classe == "IFCBUILDINGSTOREY":
            etages.append((texte_step(_arg(a, 2)) or u"(sans nom)",
                           nombre_step(_arg(a, 9))))
        elif classe == "IFCMAPCONVERSION":
            r["map_conversion"] = {
                "est": nombre_step(_arg(a, 2)),
                "nord": nombre_step(_arg(a, 3)),
                "hauteur": nombre_step(_arg(a, 4)),
                "x_abscisse": nombre_step(_arg(a, 5)),
                "x_ordonnee": nombre_step(_arg(a, 6)),
                "echelle": nombre_step(_arg(a, 7)),
            }
        elif classe == "IFCPROJECTEDCRS":
            r["crs"] = texte_step(_arg(a, 0)) or u""
        elif classe == "IFCAPPLICATION" and not r["application"]:
            nom = texte_step(_arg(a, 2)) or u""
            version = texte_step(_arg(a, 1)) or u""
            r["application"] = (nom + u" " + version).strip()

    etages.sort(key=lambda e: (e[1] is None, e[1] if e[1] is not None else 0.0))
    r["etages"] = etages

    # Unite de longueur : celle de l'IfcUnitAssignment, sinon la premiere.
    candidats = []
    if unite_assign:
        refs = unite_assign[0] if isinstance(unite_assign[0], list) else unite_assign
        candidats = [x for x in refs if isinstance(x, unicode) or isinstance(x, str)]
    candidats += list(entites.keys())
    for ident in candidats:
        e = entites.get(ident)
        if e is None:
            continue
        libelle, facteur = _unite_longueur(e[0], e[1])
        if libelle:
            r["unite_longueur"] = libelle
            r["facteur_metre"] = facteur
            break


def _unite_longueur(classe, a):
    if classe == "IFCSIUNIT" and enum_step(_arg(a, 1)) == "LENGTHUNIT":
        prefixe = enum_step(_arg(a, 2))
        nom = enum_step(_arg(a, 3)) or "METRE"
        facteur = _PREFIXES_SI.get(prefixe, 1.0) if prefixe else 1.0
        libelle = {1.0: u"m", 1e-3: u"mm", 1e-2: u"cm", 1e-1: u"dm",
                   1e3: u"km"}.get(facteur, (prefixe or u"") + nom)
        return libelle, facteur
    if classe == "IFCCONVERSIONBASEDUNIT" and enum_step(_arg(a, 1)) == "LENGTHUNIT":
        nom = (texte_step(_arg(a, 2)) or u"").upper()
        facteur = {"FOOT": 0.3048, "INCH": 0.0254, "YARD": 0.9144}.get(nom)
        return (nom.lower() or u"unite convertie"), facteur
    return None, None


# =============================================================================
# Alertes
# =============================================================================
def _dans(v, plage):
    return v is not None and plage[0] <= v <= plage[1]


def alertes(r):
    """[(niveau, texte)] ; niveau = 'ok', 'info', 'attention'."""
    a = []
    if r.get("erreur"):
        a.append(("attention", u"Lecture incomplete : " + r["erreur"]))
    if r.get("interrompu"):
        a.append(("info", u"Analyse interrompue : comptes partiels."))

    # Unite
    f = r.get("facteur_metre")
    if r.get("unite_longueur") and f not in (1.0, 1e-3, 1e-2):
        a.append(("attention", u"Unite de longueur {0} : verifier l'echelle "
                               u"apres import.".format(r["unite_longueur"])))

    # Georeferencement
    mc = r.get("map_conversion")
    if mc and mc.get("est") is not None and mc.get("nord") is not None:
        fac = f or 1.0
        # Eastings/Northings sont dans l'unite du CRS cible, en general le
        # metre ; si les valeurs sont 1000x trop grandes, c'est du mm.
        e, n = mc["est"], mc["nord"]
        note = u""
        if not (_dans(e, _LV95[0]) or _dans(e, _LV03[0])) and fac == 1e-3:
            e, n = e / 1000.0, n / 1000.0
            note = u" - valeurs ecrites en mm"
        if _dans(e, _LV95[0]) and _dans(n, _LV95[1]):
            a.append(("ok", u"IfcMapConversion en LV95 (E {0:,.0f} / N {1:,.0f}{2})."
                            .format(e, n, note).replace(u",", u"'")))
        elif _dans(e, _LV03[0]) and _dans(n, _LV03[1]):
            a.append(("attention", u"IfcMapConversion en LV03 (ancien cadre) : "
                                   u"+2'000'000 / +1'000'000 pour LV95."))
        else:
            a.append(("info", u"IfcMapConversion hors plages suisses "
                              u"(E {0} / N {1}).".format(mc["est"], mc["nord"])))
        if r.get("crs"):
            a.append(("info", u"Systeme de reference : " + r["crs"]))
    else:
        if r.get("schema", u"").upper().startswith(u"IFC2X"):
            a.append(("info", u"IFC 2x3 : pas d'IfcMapConversion possible ; "
                              u"georeferencement seulement par le site "
                              u"(lat/long) ou des Psets."))
        else:
            a.append(("attention", u"Pas d'IfcMapConversion : le fichier n'est "
                                   u"pas georeference en coordonnees projetees."))

    lat, lon = r.get("latitude"), r.get("longitude")
    if lat is not None and lon is not None:
        if abs(lat) < 1e-6 and abs(lon) < 1e-6:
            a.append(("attention", u"Latitude / longitude du site nulles."))
        elif not (45.5 <= lat <= 48.0 and 5.8 <= lon <= 10.7):
            a.append(("info", u"Site hors de Suisse (lat {0:.4f}, long {1:.4f})."
                              .format(lat, lon)))

    # Contenu
    comptes = r.get("comptes") or {}
    nb_elem = sum(v for k, v in comptes.items() if k in CLASSES_ELEMENTS)
    nb_proxy = comptes.get("IFCBUILDINGELEMENTPROXY", 0)
    if nb_elem and nb_proxy * 100.0 / nb_elem >= 30.0:
        a.append(("attention", u"{0} % des elements sont des proxys "
                               u"(IfcBuildingElementProxy) : categories Revit "
                               u"generiques.".format(int(nb_proxy * 100.0 / nb_elem))))
    if r.get("analyse") and not r.get("interrompu"):
        if nb_elem == 0:
            a.append(("attention", u"Aucun element de construction reconnu."))
        if not r.get("etages"):
            a.append(("attention", u"Aucun IfcBuildingStorey."))
    if comptes.get("IFCSPACE", 0):
        a.append(("info", u"{0} espace(s) IfcSpace : volumes visibles dans le "
                          u"lien selon les reglages de vue.".format(comptes["IFCSPACE"])))
    if comptes.get("IFCOPENINGELEMENT", 0):
        a.append(("info", u"{0} ouverture(s) IfcOpeningElement.".format(
            comptes["IFCOPENINGELEMENT"])))

    schema = r.get("schema", u"").upper()
    if u"IFC4X3" in schema or u"IFC4X1" in schema or u"IFC4X2" in schema:
        a.append(("attention", u"Schema {0} : support par l'importeur IFC de "
                               u"cette version de Revit a confirmer."
                               .format(r["schema"])))

    mo = r.get("octets", 0) / 1048576.0
    if mo >= 200.0:
        a.append(("attention", u"Fichier de {0:.0f} Mo : import long, preferer "
                               u"le mode Reference.".format(mo)))
    return a


# =============================================================================
# Rendu texte (panneau de detail, presse-papiers)
# =============================================================================
def _fmt_nb(v):
    return u"{0:,}".format(int(v)).replace(u",", u"'")


def _fmt_m(v, facteur):
    if v is None:
        return u"-"
    if facteur:
        return u"{0:+.3f} m".format(v * facteur)
    return u"{0}".format(v)


def classes_principales(r, limite=25):
    """[(classe, libelle, nombre)] des elements, tries par nombre."""
    comptes = r.get("comptes") or {}
    lignes = [(k, LIBELLES.get(k, u""), v) for k, v in comptes.items()
              if k in CLASSES_ELEMENTS or k in ("IFCOPENINGELEMENT", "IFCSPACE",
                                                 "IFCGRID", "IFCANNOTATION")]
    lignes.sort(key=lambda x: -x[2])
    return lignes[:limite]


def rapport_texte(r):
    """Resume lisible de l'analyse (unicode, lignes separees par \\n)."""
    L = []
    L.append(r.get("nom", u""))
    L.append(u"=" * 60)
    if not r.get("analyse") and r.get("erreur"):
        L.append(u"Analyse impossible : " + r["erreur"])
        return u"\n".join(L)
    L.append(u"Taille          : {0:.1f} Mo   ({1} entites, lu en {2:.1f} s)".format(
        r.get("octets", 0) / 1048576.0, _fmt_nb(r.get("nb_entites", 0)),
        r.get("duree", 0.0)))
    L.append(u"Schema          : " + (r.get("schema") or u"-"))
    if r.get("vue_definition"):
        L.append(u"Vue definition  : " + r["vue_definition"])
    L.append(u"Logiciel        : " + (r.get("application") or r.get("logiciel")
                                       or r.get("preprocesseur") or u"-"))
    if r.get("date"):
        L.append(u"Date            : " + r["date"])
    auteur = u" / ".join(x for x in (r.get("auteur"), r.get("organisation")) if x)
    if auteur:
        L.append(u"Auteur          : " + auteur)
    if r.get("projet") or r.get("projet_long"):
        L.append(u"Projet          : " + u" - ".join(
            x for x in (r.get("projet"), r.get("projet_long")) if x))
    if r.get("phase"):
        L.append(u"Phase           : " + r["phase"])
    if r.get("site"):
        L.append(u"Site            : " + r["site"])
    if r.get("batiment"):
        L.append(u"Batiment        : " + r["batiment"])
    L.append(u"Unite longueur  : " + (r.get("unite_longueur") or u"-"))

    L.append(u"")
    L.append(u"GEOREFERENCEMENT")
    mc = r.get("map_conversion")
    if mc:
        rot = u"-"
        xa, xo = mc.get("x_abscisse"), mc.get("x_ordonnee")
        if xa is not None and xo is not None:
            import math
            rot = u"{0:.4f} deg".format(math.degrees(math.atan2(xo, xa)))
        L.append(u"  MapConversion : E {0}  N {1}  H {2}".format(
            mc.get("est"), mc.get("nord"), mc.get("hauteur")))
        L.append(u"  Rotation axe X: {0}   Echelle : {1}".format(
            rot, mc.get("echelle") if mc.get("echelle") is not None else u"1"))
        if r.get("crs"):
            L.append(u"  CRS           : " + r["crs"])
    else:
        L.append(u"  MapConversion : aucune")
    if r.get("latitude") is not None:
        L.append(u"  Site lat/long : {0:.6f} / {1:.6f}".format(
            r["latitude"], r["longitude"] or 0.0))
    if r.get("altitude_site") is not None:
        L.append(u"  Altitude site : {0}".format(
            _fmt_m(r["altitude_site"], r.get("facteur_metre"))))

    L.append(u"")
    L.append(u"ETAGES ({0})".format(len(r.get("etages") or [])))
    for nom, alt in r.get("etages") or []:
        L.append(u"  {0:>12}  {1}".format(_fmt_m(alt, r.get("facteur_metre")), nom))

    L.append(u"")
    L.append(u"CONTENU (classes principales)")
    for classe, lib, nb in classes_principales(r):
        L.append(u"  {0:>8}  {1:<28} {2}".format(_fmt_nb(nb), classe, lib))

    al = r.get("alertes") or []
    if al:
        L.append(u"")
        L.append(u"POINTS D'ATTENTION")
        marque = {"ok": u"[OK]", "info": u"[i] ", "attention": u"[!] "}
        for niveau, txt in al:
            L.append(u"  {0} {1}".format(marque.get(niveau, u"    "), txt))
    return u"\n".join(L)


def resume_court(r):
    """(schema_court, logiciel_court, nb_alertes_attention) pour la liste."""
    schema = (r.get("schema") or u"").split(u",")[0].strip()
    logiciel = r.get("application") or r.get("logiciel") or u""
    if len(logiciel) > 40:
        logiciel = logiciel[:38] + u".."
    nb = sum(1 for niv, _t in (r.get("alertes") or []) if niv == "attention")
    return schema, logiciel, nb


# =============================================================================
# GlobalId par classe (filtrage d'elements apres import)
# =============================================================================
# Profiles qu'un logiciel d'assemblage (IdeaConnection, Tekla...) exporte en
# troncons autour du noeud : deja presents dans la maquette Revit.
CLASSES_PROFILS = ("IFCBEAM", "IFCBEAMSTANDARDCASE", "IFCCOLUMN",
                   "IFCCOLUMNSTANDARDCASE", "IFCMEMBER",
                   "IFCMEMBERSTANDARDCASE")


def guids_par_classe(chemin, classes):
    """
    {classe: [GlobalId, ...]} pour les classes demandees (noms en
    majuscules, ex. "IFCBEAM"). Leve une exception si le fichier est illisible.
    """
    voulues = set(c.upper() for c in classes)
    res = {}
    dans_donnees = False
    for instr, _l in _instructions(_lignes(chemin)):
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
        classe = instr[egal + 1:par].strip().upper()
        if classe not in voulues:
            continue
        # GlobalId = premier argument, toujours une chaine de 22 caracteres
        debut = instr.find(u"'", par)
        fin = instr.find(u"'", debut + 1)
        if debut > 0 and fin > debut:
            res.setdefault(classe, []).append(instr[debut + 1:fin])
    return res
