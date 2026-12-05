#include "WSxM_header.hpp"

#include <sstream>
#include <iomanip>
#include <cassert>

FileIdStruc FileId[] = {
    {0, "SPM Image",  "Topography",                    "SxM Image file\r\n",                      ".top",   "-TOPO"},
    {1, "SPM Movie",  "Topography Movie",              "Movie Image file\r\n",                    ".mpp",   "-MOVIE"},
    {2, "CITS File",  "Current Imaging Tunneling Spectroscopy", "Spectroscopy Imaging Image file\r\n", ".cit", "-CITS"},
    {3, "IV File",    "IV Curve",                      "IV curve file\r\n",                       ".iv.cur","-IV"},
    {4, "IZ File",    "IZ Curve",                      "IZ curve file\r\n",                       ".iz.cur","-IZ"},
    {5, "ZV File",    "ZV Curve",                      "ZV curve file\r\n",                       ".zv.cur","-ZV"},
    {6, "FZ File",    "FZ Curve",                      "FZ curve file\r\n",                       ".fz.cur","-FZ"},
    {7, "Generic Curves", "Generic Curve",             "Generic curve file\r\n",                  ".curve", "-generic"},
    {8, nullptr, nullptr, nullptr, nullptr, nullptr}
};

void WSxMHeader::clear() {
    m_fields.clear();
}

void WSxMHeader::addValue(std::string_view title, std::string_view label, std::string_view value) {
    m_fields.push_back(Field{std::string(title), std::string(label), std::string(value)});
}

void WSxMHeader::setAsString(std::string_view title, std::string_view label, std::string_view value) {
    for (auto& f : m_fields) {
        if (f.title == title && f.label == label) {
            f.value.assign(value);
            return;
        }
    }
    addValue(title, label, value);
}

void WSxMHeader::setAsInt(std::string_view title, std::string_view label, int v) {
    std::ostringstream oss;
    oss << v;
    setAsString(title, label, oss.str());
}

void WSxMHeader::setAsFloating(std::string_view title, std::string_view label, double v) {
    std::ostringstream oss;
    oss.setf(std::ios::fixed);
    oss << std::setprecision(61) << v;
    setAsString(title, label, oss.str());
}

// Escape like the legacy code: "\" -> "\\", CRLF -> "\n"
std::string WSxMHeader::escape(std::string s) {
    // Replace backslash first
    std::string out;
    out.reserve(s.size() * 2);
    for (char c : s) {
        if (c == '\\') { out += "\\\\"; }
        else out += c;
    }
    // Replace CRLF and LF with \n (legacy logic condensed)
    std::string out2;
    out2.reserve(out.size());
    for (size_t i = 0; i < out.size(); ++i) {
        if (out[i] == '\r') {
            if (i + 1 < out.size() && out[i + 1] == '\n') { out2 += "\\n"; ++i; }
            else { out2 += "\\n"; }
        } else if (out[i] == '\n') {
            out2 += "\\n";
        } else {
            out2 += out[i];
        }
    }
    return out2;
}

void WSxMHeader::removeLeftRightSpaces(std::string& s) {
    auto isspaceu = [](unsigned char c){ return std::isspace(c) != 0; };
    auto begin = std::find_if_not(s.begin(), s.end(), isspaceu);
    auto endr = std::find_if_not(s.rbegin(), s.rend(), isspaceu).base();
    if (begin >= endr) { s.clear(); return; }
    s = std::string(begin, endr);
}

void WSxMHeader::sortLegacyOrder() const {
    // This function was a no-op in legacy until just before write; we do it when rendering.
}

std::string WSxMHeader::renderBody() const {
    // Copy and sort like the legacy bubble sort (title then label)
    std::vector<Field> fields = m_fields;
    std::stable_sort(fields.begin(), fields.end(), [](const Field& a, const Field& b) {
        if (a.title != b.title) return a.title < b.title;
        return a.label < b.label;
    });

    std::ostringstream body;

    std::string currentTitle;
    for (const auto& f : fields) {
        if (f.title != currentTitle) {
            currentTitle = f.title;
            // Write blank line + [title] + blank line
            std::string escTitle = escape(currentTitle);
            body << "\r\n[" << escTitle << "]\r\n\r\n";
        }
        std::string escLabel = escape(f.label);
        std::string escValue = escape(f.value);
        removeLeftRightSpaces(escValue);
        body << "    " << escLabel << ": " << escValue << "\r\n";
    }
    body << "\r\n[" << IMAGE_HEADER_END_TEXT << "]\r\n";
    return body.str();
}

static int num_digits_for_int(int n) {
    if (n <= 0) return 1;
    int d = 0;
    while (n) { n /= 10; ++d; }
    return d;
}

// Compute header size including its own digit count (stable fixed point)
int WSxMHeader::calcHeaderSizeStable(int basePrefixLen, const std::string& body) {
    // Prefix: TEXT_COPYRIGHT + id-tag + IMAGE_HEADER_SIZE_TEXT
    // Then: <digits><CRLF> + body
    // size = basePrefixLen + digits + 2 + body.size()
    // digits depends on size: solve by trying until fixed.
    int digits = 1;
    while (true) {
        int size = basePrefixLen + digits + 2 + static_cast<int>(body.size());
        int nd = num_digits_for_int(size);
        if (nd == digits) return size;
        digits = nd;
    }
}

void WSxMHeader::write(std::ostream& os, const char* typeName) const {
    // Body first
    const std::string body = renderBody();

    // Determine id-tag line (second line)
    const char* idtag = STM_IMAGE_FILE_ID;
    if (typeName != nullptr) {
        for (FileIdStruc* p = FileId; p && p->name; ++p) {
            if (std::strstr(p->name, typeName)) {
                idtag = p->fileidtag ? p->fileidtag : STM_IMAGE_FILE_ID;
                break;
            }
        }
    }

    // Compute base prefix length
    const int prefixLen = static_cast<int>(std::strlen(TEXT_COPYRIGHT_NANOTEC))
                        + static_cast<int>(std::strlen(idtag))
                        + static_cast<int>(std::strlen(IMAGE_HEADER_SIZE_TEXT));

    const int headerSize = calcHeaderSizeStable(prefixLen, body);

    // Write full header
    os << TEXT_COPYRIGHT_NANOTEC;
    os << idtag;
    os << IMAGE_HEADER_SIZE_TEXT << headerSize << "\r\n";
    os << body;
}
