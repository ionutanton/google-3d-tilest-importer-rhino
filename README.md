# Google Earth 3D Tiles Importer for Rhino

Un script avansat scris în Python pentru Rhinoceros 3D, care automatizează procesul de descărcare și importare a modelelor 3D bazate pe standardul **3D Tiles** (inclusiv datele fotogrammetrice din Google Earth). Acesta îți permite să aduci direct în Rhino contextul urban 3D de care ai nevoie.

![Google Earth 3D Tiles Importer](google-3d-tiles.jpg)

## 🚀 Caracteristici principale

- **Import pe bază de coordonate**: Introduci Latitudinea și Longitudinea, iar scriptul descarcă zona vizată.
- **Setare Rază și Nivel de Detaliu (LOD)**: Ai control complet asupra dimensiunii suprafeței descărcate și a calității (rezoluției) geometriei, astfel încât să poți gestiona eficient resursele calculatorului.
- **Căutare ierarhică inteligentă (Radial LOD Search)**: Descarcă doar tile-urile din raza selectată, optimizând masiv timpul și datele transferate.
- **Aliniere ECEF la sistemul local**: Calculează automat proiecția WGS-84 și curburii Pământului pentru ca modelul să aterizeze corect în sistemul cartezian local din Rhino.
- **Compatibil Map Target API**: Suportă chei de la Google Maps API pentru descărcarea datelor oficiale Photorealistic 3D Tiles.
- **Jurnalizare Exhausivă**: Monitorizare constantă și sistem robust de cache, evitând redescărcarea acelorași date.

## ⚙️ Cum se instalează și se folosește

1. **Cerințe**: Rhinoceros 3D (Rhino 8 care suportă Python 3 prin `scriptcontext`).
2. Obține un **API Key** valid pentru Google Maps Platform, cu suport pentru *Map Tiles API*.
3. Lansează Rhino, tastează comanda `RunPythonScript` (sau `ScriptEditor`) și deschide fișierul `google-3d-tilesert-importer.py`.
4. În fereastra de interfață, introdu:
   - Latitudinea și Longitudinea
   - Raza dorită în metri
   - LOD-ul (Nivelul de Detaliu)
   - Cheia Google API (va fi salvată automat lângă fișierul curent dacă rulezi într-un fișier salvat)
5. Apasă pe **Download & Import**. Urmărește bara de status din Rhino pentru actualizări live. Modelele vor fi plasate pe un layer dedicat.

---

# ☕ Susține Proiectul

Această aplicație a fost creată pentru a automatiza procesul repetitiv de import și creare a contextului urban pentru proiectele de arhitectură și pentru a salva ore prețioase de muncă. Este un instrument dezvoltat pentru a rezolva o problemă reală din fluxul nostru de lucru și este oferit gratuit comunității de proiectanți si studenți.

Dacă acest soft te-a ajutat să livrezi un proiect mai repede și ți-a salvat timp pe care altfel l-ai fi pierdut cu descărcări și alinieri manuale, ia în calcul să susții dezvoltarea lui. Codul este scris și întreținut în timpul meu liber, iar orice sprijin mă ajută să păstrez aplicația gratuită, funcțională și să îi adaug noi îmbunătățiri pe viitor.

👉 **[Fă-mi cinste cu o cafea pe Buy Me a Coffee!](https://buymeacoffee.com/ionutanton)**

*Mulțumesc! Orice contribuție este enorm apreciată.*