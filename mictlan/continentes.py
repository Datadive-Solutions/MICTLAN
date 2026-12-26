"""Region comercial de cada pais, para buscar por zonas."""
_REGIONES = {
    "Europa": "Albania, Alemania, Andorra, Austria, Bosnia y Herzegovina, Bulgaria, Bélgica, Croacia, Dinamarca, "
              "Escocia, Eslovaquia, Eslovenia, España, Estonia, Finlandia, Francia, Gales, Grecia, Hungría, "
              "Inglaterra, Irlanda, Irlanda del Norte, Islandia, Italia, Letonia, Liechtenstein, Lituania, "
              "Luxemburgo, Macedonia del Norte, Malta, Montenegro, Mónaco, Noruega, Países Bajos, Polonia, "
              "Portugal, Reino Unido, República Checa, Rumania, Rusia, Serbia, Suecia, Suiza",
    "Asia": "Camboya, China, Corea del Norte, Corea del Sur, Hong Kong, India, Indonesia, Japón, Laos, Malasia, "
            "Maldivas, Mongolia, Nepal, Singapur, Sri Lanka, Tailandia, Taiwan, Vietnam",
    "Medio Oriente": "Emiratos Árabes Unidos, Israel, Jordania, Turquía",
    "África": "Argelia, Botsuana, Egipto, Kenia, Marruecos, Namibia, Ruanda, Sudáfrica, Tanzania, Túnez, Uganda, "
              "Zambia, Zimbabue",
    "Norteamérica": "México",
    "Centroamérica": "Costa Rica, El Salvador, Guatemala, Honduras, Panamá",
    "Sudamérica": "Argentina, Bolivia, Brasil, Chile, Colombia, Ecuador, Perú, Uruguay",
}
CONTINENTE = {pais: region for region, lista in _REGIONES.items() for pais in lista.split(", ")}
