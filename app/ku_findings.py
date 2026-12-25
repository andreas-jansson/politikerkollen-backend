"""Konstitutionsutskottets anmärkningar om ministrars egna ekonomiska intressen.

Slutsatserna i ett granskningsbetänkande går inte att tolka maskinellt utan risk för fel om en namngiven
person. De är därför lästa och införda för hand. Importen kontrollerar att varje citat står ordagrant i
betänkandet och avbryter annars. Ett nytt betänkande (KU20) kommer i juni varje år och ska läggas till här.
"""

from dataclasses import dataclass

# Genomlästa betänkanden, även de utan sådana anmärkningar.
REVIEWED = {"HA01KU20": "2022/23", "HB01KU20": "2023/24", "HC01KU20": "2024/25", "HD01KU20": "2025/26"}


@dataclass(frozen=True)
class KuFinding:
    document_id: str
    section: str
    riksdag_id: str
    last_name: str  # Kontroll mot felskrivet id.
    role: str
    title: str
    quotes: tuple[str, ...]


KU_FINDINGS = [
    KuFinding(
        "HD01KU20", "4.2", "0224712677012", "Pehrson", "Tidigare utbildningsminister",
        "Anmälde inte hela sitt innehav av aktier och andra finansiella instrument under 2024",
        (
            "Utskottet konstaterar att den tidigare utbildningsministern själv medgett att han av förbiseende "
            "underlåtit att anmäla sitt totala innehav av finansiella instrument under 2024.",
        ),
    ),
    KuFinding(
        "HD01KU20", "4.3", "0572788110724", "Malmer Stenergard", "Dåvarande migrationsminister",
        "Anmälde ett aktieköp först efter fyra veckor. Utskottet anser att innehavet kan ge anledning att "
        "ifrågasätta deltagandet i ett regeringsbeslut, även om bolaget inte var part i ärendet",
        (
            "Även om bolaget inte var part i det regeringsärende som rörde Försvarsmaktens bemyndigande att "
            "anskaffa stridsfordon anser utskottet att aktieinnehavet kan ge anledning att ifrågasätta "
            "statsrådets deltagande i regeringsbeslutet eftersom ett sådant deltagande alltid kan ge upphov till "
            "tvivel om huruvida de överväganden som görs är fria från privatekonomiska intressen.",
            "Möjligheten för andra att uppmärksamma eventuella intressekonflikter och jävssituationer "
            "försvårades också av att statsrådet dröjde fyra veckor med att anmäla köpet av aktierna till "
            "Regeringskansliet.",
        ),
    ),
    KuFinding(
        "HD01KU20", "4.4", "023767922422", "Persson", "Tidigare utbildningsminister",
        "Köpte aktier i Ericsson kort efter att ha deltagit i ett beslut om ett program där bolaget ingår och "
        "anmälde köpet efter ungefär fem månader. Utskottet såg inget formellt jäv men anser att agerandet i sin "
        "helhet inte lever upp till regeringsformens krav",
        (
            "Även om någon formell jävssituation inte kan anses ha förelegat vid tiden för det aktuella "
            "regeringsbeslutet anser utskottet att det tidigare statsrådets agerande i sin helhet inte lever upp "
            "till de krav som följer av 6 kap. 2 § andra stycket regeringsformen.",
            "Möjligheten för andra att uppmärksamma eventuella intressekonflikter och jävssituationer "
            "försvårades också av att det tidigare statsrådet dröjde ungefär fem månader med att anmäla köpet av "
            "aktierna till Regeringskansliet.",
        ),
    ),
]
