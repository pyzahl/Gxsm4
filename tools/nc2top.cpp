/* -*-coding: utf-8;-*- */

#include "nc2top.hpp"

#include <netcdf>
#include <fstream>
#include <iostream>
#include <iomanip>
#include <sstream>
#include <vector>
#include <string>
#include <cstring>
#include <cmath>
#include <algorithm>

using namespace netCDF;

// Return codes (kept as in header)
inline constexpr int FIO_OK = 0;
inline constexpr int FIO_NO_NAME = 1;
inline constexpr int FIO_NOT_RESPONSIBLE_FOR_THAT_FILE = 2;
inline constexpr int FIO_OPEN_ERR = 3;
inline constexpr int FIO_NO_NETCDFXSMFILE = 4;
inline constexpr int FIO_INVALID_FILE = 5;

// Units table (same as legacy)
UnitsTable XsmUnitsTable[] = {
    { "AA", UTF8_ANGSTROEM,   "\305",    1e0, ".1f", ".3f" },
    { "nm", "nm",  "nm",     10e0, ".1f", ".4f" },
    { "um", UTF8_MU "m",  "\265m",     10e3, ".1f", ".7f" },
    { "mm", "mm",  "mm",     10e6, ".1f", ".10f" },
    { "BZ", "%BZ", "%BZ",     1e0, ".1f", ".3f" },
    { "sec","\"",  "\"",      1e0, ".1f", ".6f" },
    { "V",  "V",   "V",       1e0, ".2f", ".5f" },
    { "1",  "a.u.",   "a.u.", 1e0, ".3f", ".0f" },
    { "Amp", "A",  "A",       1e9, "g", "g" },
    { "nA", "nA",  "nA",      1e0, ".2f", ".5f" },
    { "pA", "pA",  "pA",      1e-3, ".1f", ".2f" },
    { "nN", "nN",  "nN",      1e0, ".2f", ".3f" },
    { "Hz", "Hz",  "Hz",      1e0, ".2f", ".3f" },
    { "K",  "K",   "K",       1e0, ".2f", ".3f" },
    { "amu","amu", "amu",     1e0, ".1f", ".2f" },
    { "CPS","Cps", "Cps",     1e0, ".1f", ".6f" },
    { "Int","Int", "Int",     1e0, ".1f", ".6f" },
    { "A/s","A/s", "A/s",     1e0, ".2f", ".3f" },
    { nullptr,  nullptr, nullptr,      0e0, nullptr, nullptr }
};

/*----------------------------------------------------------------------
Helpers from the legacy API, adapted to C++
----------------------------------------------------------------------*/
void SetUnit(char* sValue, const char* sUnit, double dValue, double dFactor) {
    UnitsTable* UnitPtr = XsmUnitsTable;
    char prec_str[WSXM_MAXCHARS];
    std::string finalUnit = sUnit ? sUnit : "";

    dValue = dValue * dFactor;

    if (finalUnit == "nA") {
        if (((int)(dValue * IS_PICO_AMP)) == 0) {
            finalUnit = "pA";
        }
    }

    if (finalUnit == "Deg" || finalUnit == "deg" || finalUnit == "Grad") {
        std::snprintf(sValue, WSXM_MAXCHARS, "%g %c", dValue, 176);
        return;
    }

    for (; UnitPtr->alias; UnitPtr++) {
        if (finalUnit == UnitPtr->alias) break;
    }

    if (!UnitPtr->alias) {
        std::snprintf(sValue, WSXM_MAXCHARS, "%g %s", dValue, finalUnit.c_str());
        OUTPUT << "nc2top:\tdata will be saved with unit that is given by a custom string\n";
    } else {
        if (std::strcmp(UnitPtr->alias, "AA") == 0 || std::strcmp(UnitPtr->alias, "Ang") == 0) {
            std::snprintf(prec_str, WSXM_MAXCHARS, "%%%s %%c", UnitPtr->prec2);
            std::snprintf(sValue, WSXM_MAXCHARS, prec_str, dValue / UnitPtr->fac, 197);
            return;
        } else if (std::strcmp(UnitPtr->alias, "um") == 0) {
            std::snprintf(prec_str, WSXM_MAXCHARS, "%%%s %%c", UnitPtr->prec2);
            std::snprintf(sValue, WSXM_MAXCHARS, prec_str, dValue / UnitPtr->fac, 181);
            std::strncat(sValue, "m", 1);
            return;
        } else {
            std::snprintf(prec_str, WSXM_MAXCHARS, "%%%s %%s", UnitPtr->prec2);
            std::snprintf(sValue, WSXM_MAXCHARS, prec_str, dValue / UnitPtr->fac, UnitPtr->s);
        }
    }
}

void ReplaceChar(char* string, char oldpiece, char newpiece) {
    if (!string) return;
    for (; *string; ++string) {
        if (*string == oldpiece) *string = newpiece;
    }
}

void SeparateLine(char* sInput, char* sOutput, char cSeparator) {
    if (!sInput || !sOutput) return;
    for (; *sInput; ++sInput) {
        if (*sInput == cSeparator) {
            break;
        } else {
            std::strncat(sOutput, sInput, 1);
        }
    }
}

void ClearString(char* sInput) {
    if (!sInput) return;
    for (int i = 0; i < WSXM_MAXCHARS; i++) sInput[i] = 0;
}

void KillSpace(char* sInput) {
    if (!sInput) return;
    int i = static_cast<int>(std::strlen(sInput)) - 1;
    while (i >= 0) {
        unsigned char c = static_cast<unsigned char>(sInput[i]);
        if (c > 0 && c <= 33) {
            sInput[i] = '\0';
            --i;
        } else {
            break;
        }
    }
}

void itoc(int x, char* sChar) {
    if (!sChar) return;
    sChar[0] = static_cast<char>(x / 100) + 48;
    sChar[1] = static_cast<char>((x - x / 100 * 100) / 10) + 48;
    sChar[2] = static_cast<char>(x - x / 100 * 100 - (x - x / 100 * 100) / 10 * 10) + 48;
    sChar[3] = '\0';
}

bool GetUnit(char* unit, const NcVar& variable) {
    UnitsTable* UnitPtr = XsmUnitsTable;
    std::string u;

    auto attVarUnit = variable.getAtt("var_unit");
    auto attUnit = variable.getAtt("unit");
    if (!attVarUnit.isNull()) {
        try { attVarUnit.getValues(u); } catch (...) {}
    } else if (!attUnit.isNull()) {
        try { attUnit.getValues(u); } catch (...) {}
    } else {
        return false;
    }

    if (u == "Ang" || u == "Å") u = "AA";
    if (u == "Volt") u = "V";

    std::snprintf(unit, WSXM_MAXCHARS, "%s", u.c_str());

    for (; UnitPtr->alias; UnitPtr++) {
        if (UnitPtr->alias == nullptr) return false;
        if (!std::strcmp(unit, UnitPtr->alias)) return true;
    }
    return true;
}

/*----------------------------------------------------------------------
Binary writers: std::ofstream-based
Mirror mapping note:
We map input slab [rows][columns] and write mirrored around center as legacy:
val = slab[(rows - 1 - y) + (columns - 1 - x) * rows] for linearized col-major by rows.
----------------------------------------------------------------------*/
static inline size_t idxYX(size_t y, size_t x, size_t rows, size_t columns) {
    // legacy linearization used loops y,x and accessed [y][x]; we store as row-major (y*columns + x)
    return y * columns + x;
}

int WriteData_cits(const std::string& outPath, const NcVar& Data, const std::vector<float>& ramp, double Vbias) {
    std::ofstream ofs(outPath, std::ios::binary | std::ios::app);
    if (!ofs) {
        OUTPUT << "nc2top:\tnot able to open destination file for writing binary data\n";
        return 1;
    }
    OUTPUT << "nc2top:\topened destination file for writing binary data\n";

    size_t time    = Data.getDim(0).getSize();
    size_t value   = Data.getDim(1).getSize();
    size_t rows    = Data.getDim(2).getSize();
    size_t columns = Data.getDim(3).getSize();

    // choose topo image closest to Vbias
    size_t topopos = 0;
    double curdelta = std::fabs(Vbias - (ramp.empty() ? 0.0 : ramp[0]));
    for (size_t i = 0; i < value && i < ramp.size(); ++i) {
        double d = std::fabs(Vbias - ramp[i]);
        if (d < curdelta) { curdelta = d; topopos = i; }
    }
    OUTPUT << "nc2top:\tTopography Image " << topopos << " with Ramp Value: "
           << (topopos < ramp.size() ? ramp[topopos] : 0.0) << "V Topobias: " << Vbias << "V\n";

    const NcType type = Data.getType();

    auto read_slab = [&](size_t t, size_t v, void* buf) {
        std::vector<size_t> start{t, v, 0, 0};
        std::vector<size_t> count{1, 1, columns, rows};
        Data.getVar(start, count, buf);
    };

    auto write_mirror = [&](const std::vector<double>& slab2d) {
        for (size_t y = 0; y < rows; ++y) {
            for (size_t x = 0; x < columns; ++x) {
                double val = slab2d[idxYX(rows - 1 - y, columns - 1 - x, rows, columns)];
                ofs.write(reinterpret_cast<const char*>(&val), sizeof(double));
            }
        }
    };

    if (type == ncShort) {
        // Topo
        {
            std::vector<short> topo(rows * columns);
            read_slab(0, topopos, topo.data());
            std::vector<double> dbl(topo.size());
            std::transform(topo.begin(), topo.end(), dbl.begin(),
                           [](short s){ return static_cast<double>(s); });
            write_mirror(dbl);
        }
        // Spectroscopy images
        for (size_t i = 0; i < value; ++i) {
            std::vector<short> img(rows * columns);
            read_slab(0, i, img.data());
            std::vector<double> dbl(img.size());
            std::transform(img.begin(), img.end(), dbl.begin(),
                           [](short s){ return static_cast<double>(s); });
            write_mirror(dbl);
        }
    } else if (type == ncFloat) {
        // Topo
        {
            std::vector<float> topo(rows * columns);
            read_slab(0, topopos, topo.data());
            std::vector<double> dbl(topo.size());
            std::transform(topo.begin(), topo.end(), dbl.begin(),
                           [](float f){ return static_cast<double>(f); });
            write_mirror(dbl);
        }
        for (size_t i = 0; i < value; ++i) {
            std::vector<float> img(rows * columns);
            read_slab(0, i, img.data());
            std::vector<double> dbl(img.size());
            std::transform(img.begin(), img.end(), dbl.begin(),
                           [](float f){ return static_cast<double>(f); });
            write_mirror(dbl);
        }
    } else if (type == ncDouble) {
        // Topo
        {
            std::vector<double> topo(rows * columns);
            read_slab(0, topopos, topo.data());
            write_mirror(topo);
        }
        for (size_t i = 0; i < value; ++i) {
            std::vector<double> img(rows * columns);
            read_slab(0, i, img.data());
            write_mirror(img);
        }
    }

    std::cout << "nc2top:\tData succesfully written\n";
    return 0;
}

int WriteData_topo(const std::string& outPath, const NcVar& Data) {
    std::ofstream ofs(outPath, std::ios::binary | std::ios::app);
    if (!ofs) {
        OUTPUT << "nc2top:\tnot able to open destination file for writing binary data\n";
        return 1;
    }
    OUTPUT << "nc2top:\topened destination file for writing binary data\n";

    size_t time    = Data.getDim(0).getSize();
    size_t value   = Data.getDim(1).getSize();
    size_t rows    = Data.getDim(2).getSize();
    size_t columns = Data.getDim(3).getSize();

    const NcType type = Data.getType();

    auto read_block = [&](void* buf) {
        std::vector<size_t> start{0, 0, 0, 0};
        std::vector<size_t> count{time, value, columns, rows};
        Data.getVar(start, count, buf);
    };

    auto write_mirror_from_accessor = [&](auto accessor) {
        for (size_t y = 0; y < rows; ++y) {
            for (size_t x = 0; x < columns; ++x) {
                double outv = accessor(rows - 1 - y, columns - 1 - x);
                ofs.write(reinterpret_cast<const char*>(&outv), sizeof(double));
            }
        }
    };

    if (type == ncShort) {
        std::vector<short> data(time * value * rows * columns);
        read_block(data.data());
        auto access = [&](size_t y, size_t x) -> double {
            // only first time(0) and value(0) slice like legacy
            size_t idx = (0 * value * rows * columns) + (0 * rows * columns) + (y * columns) + x;
            return static_cast<double>(data[idx]);
        };
        write_mirror_from_accessor(access);
    } else if (type == ncInt64) {
        std::vector<long long> data(time * value * rows * columns);
        read_block(data.data());
        auto access = [&](size_t y, size_t x) -> double {
            size_t idx = (0 * value * rows * columns) + (0 * rows * columns) + (y * columns) + x;
            return static_cast<double>(data[idx]);
        };
        write_mirror_from_accessor(access);
    } else if (type == ncFloat) {
        std::vector<float> data(time * value * rows * columns);
        read_block(data.data());
        auto access = [&](size_t y, size_t x) -> double {
            size_t idx = (0 * value * rows * columns) + (0 * rows * columns) + (y * columns) + x;
            return 10.0 * std::pow(2.0, -15.0) * static_cast<double>(data[idx]);
        };
        write_mirror_from_accessor(access);
    } else if (type == ncDouble) {
        std::vector<double> data(time * value * rows * columns);
        read_block(data.data());
        auto access = [&](size_t y, size_t x) -> double {
            size_t idx = (0 * value * rows * columns) + (0 * rows * columns) + (y * columns) + x;
            return data[idx];
        };
        write_mirror_from_accessor(access);
    }

    std::cout << "nc2top:\tData succesfully written\n";
    return 0;
}

int WriteData_movie(const std::string& outPath, const NcVar& Data, double dz) {
    std::ofstream ofs(outPath, std::ios::binary | std::ios::app);
    if (!ofs) {
        OUTPUT << "nc2top:\tnot able to open destination file for writing binary data\n";
        return 1;
    }
    OUTPUT << "nc2top:\topened destination file for writing binary data\n";

    size_t time    = Data.getDim(0).getSize();
    size_t value   = Data.getDim(1).getSize();
    size_t rows    = Data.getDim(2).getSize();
    size_t columns = Data.getDim(3).getSize();

    const NcType type = Data.getType();

    auto read_slab = [&](size_t t, void* buf) {
        std::vector<size_t> start{t, 0, 0, 0};
        std::vector<size_t> count{1, value, columns, rows};
        Data.getVar(start, count, buf);
    };

    auto write_frame_from_double = [&](const std::vector<double>& frame) {
        for (size_t y = 0; y < rows; ++y) {
            for (size_t x = 0; x < columns; ++x) {
                double v = frame[idxYX(rows - 1 - y, columns - 1 - x, rows, columns)];
                ofs.write(reinterpret_cast<const char*>(&v), sizeof(double));
            }
        }
    };

    if (type == ncShort) {
        std::vector<short> slab(value * rows * columns);
        std::vector<double> frame(rows * columns);
        for (size_t t = 0; t < time; ++t) {
            read_slab(t, slab.data());
            // take first value slice (0) like legacy
            for (size_t i = 0; i < rows * columns; ++i) frame[i] = dz * static_cast<double>(slab[i]);
            write_frame_from_double(frame);
        }
    } else if (type == ncFloat) {
        std::vector<float> slab(value * rows * columns);
        std::vector<double> frame(rows * columns);
        for (size_t t = 0; t < time; ++t) {
            read_slab(t, slab.data());
            for (size_t i = 0; i < rows * columns; ++i) frame[i] = static_cast<double>(slab[i]);
            write_frame_from_double(frame);
        }
    } else if (type == ncDouble) {
        std::vector<double> slab(value * rows * columns);
        for (size_t t = 0; t < time; ++t) {
            read_slab(t, slab.data());
            write_frame_from_double(slab);
        }
    }

    std::cout << "nc2top:\tData succesfully written\n";
    return 0;
}

/*----------------------------------------------------------------------
convert *.nc to WSxM file format
----------------------------------------------------------------------*/
int main(int argn, char* argv[]) {
    OUTPUT << "nc2top:\tRunning nc2top\t(netcdf-cxx4)\n";

    char input[WSXM_MAXCHARS], output[WSXM_MAXCHARS];
    char unit[WSXM_MAXCHARS];
    int argnumoffset = 0;
    ClearString(input);
    ClearString(output);
    ClearString(unit);
    double dz = 1.0;

    if (argn == 1) {
        std::cout << "nc2top:\tNeed at least one argument for input file. Type nc2top -h for help\n";
        return FIO_NO_NAME;
    } else {
        if (argn <= 2 && (!std::strcmp(argv[1], "--help") || !std::strcmp(argv[1], "-h"))) {
            std::cout << "\nnc2top: Converts GXSM (.nc) to WSxM (.top) files\n"
                      << "usage: nc2top [-v] Input [Output]\n\n"
                      << "- set -v for verbose mode. Otherwise nc2top will create no output at all!\n"
                      << "- Input needs to be a valid nc file.\n"
                      << "- You might want to enter the filename where the converted data shall be saved.\n"
                      << "  If you don't, nc2top will assume the same filename as the .nc file but with the .top extension\n\n";
            return 0;
        }

        if (argn >= 2 && (!std::strcmp(argv[1], "--verbose") || !std::strcmp(argv[1], "-v"))) {
            g_verbose = true;
            OUTPUT << "nc2top:\tVerbose mode\n";
            argnumoffset = 1;
        }

        switch (argn - argnumoffset) {
            case 2: {
                std::strncpy(input, argv[argn - 1], WSXM_MAXCHARS);
                ClearString(output);
                std::strncat(output, argv[argn - 1], int(std::strlen(argv[argn - 1])) - 2);
                std::strncat(output, "top", 3);
                break;
            }
            case 3: {
                std::strncpy(input, argv[argn - 2], WSXM_MAXCHARS);
                std::strncpy(output, argv[argn - 1], WSXM_MAXCHARS);
                break;
            }
            default: break;
        }
        OUTPUT << "nc2top:\tHaving " << (argn - 1) << " arguments\n";
        OUTPUT << "nc2top:\t1. argument: " << input << "\n";
        OUTPUT << "nc2top:\t2. argument: " << output << "\n";
    }

    if (std::strlen(input) < 3 || std::strncmp(input + std::strlen(input) - 3, ".nc", 3)) {
        std::cout << "nc2top:\tsource file is not of type netcdf\n";
        return FIO_NOT_RESPONSIBLE_FOR_THAT_FILE;
    }
    if (std::strlen(output) < 4 ||
        (std::strncmp(output + std::strlen(output) - 4, ".top", 4) &&
         std::strncmp(output + std::strlen(output) - 4, ".gsi", 4) &&
         std::strncmp(output + std::strlen(output) - 4, ".mpp", 4))) {
        std::cout << "nc2top:\tdestionation file is not of type WSxM, CITS or MPP\n";
        return FIO_NOT_RESPONSIBLE_FOR_THAT_FILE;
    }

    size_t rows = 0, columns = 0, time = 0, value = 0;
    double buffer_double = 0.0;
    char buffer_string1[WSXM_MAXCHARS];
    char buffer_string2[WSXM_MAXCHARS];
    char z_ampl[WSXM_MAXCHARS];

    // Prepare WSxM header (modern)
    WSxMHeader header;

    // Open netCDF
    std::unique_ptr<NcFile> nc;
    try {
      nc = std::make_unique<NcFile>(std::string(input), NcFile::read);
    } catch (const exceptions::NcException& e) {
      std::cout << "nc2top:\tfailed to open source file: " << e.what() << "\n";
      return FIO_OPEN_ERR;
    }

    // Update lambdas below to dereference nc
    auto hasVar = [&](const char* name) -> bool {
      auto v = nc->getVar(name);
      return !v.isNull();
    };
    
    auto getVar = [&](const char* name) -> NcVar {
      return nc->getVar(name);
    };
    
    auto getScalarString = [&](const char* attName, std::string& out, bool& found) {
      found = false;
      auto att = nc->getAtt(attName);
      if (!att.isNull()) {
        try { att.getValues(out); found = true; } catch (...) {}
      }
    };

    OUTPUT << "nc2top:\tchecking source file structure\n";
    
    auto getScalarDouble = [&](const char* name, double& out, bool& found) {
        found = false;
        auto v = nc->getVar(name);
        if (!v.isNull() && v.getDimCount() == 0) {
            try { v.getVar(&out); found = true; } catch (...) {}
        }
    };

    NcVar Data;
    std::string dataType = "double";

    if (hasVar("H")) {
        OUTPUT << "nc2top:\tstandard topography\n";
        dataType = "short";
        Data = getVar("H");
    } else if (hasVar("Intensity")) {
        OUTPUT << "nc2top:\tlong field - will be saved as double!!!\n";
        dataType = "double";
        Data = getVar("Intensity");
    } else if (hasVar("FloatField")) {
        OUTPUT << "nc2top:\tfloat field - will be saved as double!!!\n";
        dataType = "double";
        Data = getVar("FloatField");
    } else if (hasVar("DoubleField")) {
        OUTPUT << "nc2top:\tdouble field\n";
        dataType = "double";
        Data = getVar("DoubleField");
    } else if (hasVar("ByteField")) {
        std::cout << "nc2top:\tbyte field - not supported yet\n";
        return FIO_INVALID_FILE;
    } else if (hasVar("ComplexDoubleField")) {
        std::cout << "nc2top:\tcomplex field - not supported yet\n";
        return FIO_INVALID_FILE;
    } else if (hasVar("RGBA_ByteField")) {
        std::cout << "nc2top:\tRGBA byte field - not supported yet\n";
        return FIO_INVALID_FILE;
    } else {
        // try any 2D variable
        bool ok2d = false;
        for (auto& kv : nc->getVars()) {
            const NcVar& v = kv.second;
            if (v.getDimCount() == 2) {
                auto t = v.getType();
                if (t == ncByte || t == ncChar || t == ncShort || t == ncInt64 || t == ncFloat || t == ncDouble) {
                    ok2d = true;
                    break;
                } else {
                    std::cout << "nc2top:\tinput not defined!!!\n";
                    return FIO_INVALID_FILE;
                }
            }
        }
        if (ok2d) {
            OUTPUT << "nc2top:\tnative netcdf 2d data array\n";
            return FIO_OK;
        } else {
            OUTPUT << "nc2top:\tinput not defined!!!\n";
            return FIO_NO_NETCDFXSMFILE;
        }
    }

    if (Data.isNull() || Data.getDimCount() < 4) {
        std::cout << "nc2top:\tdata variable missing or has less than 4 dimensions\n";
        return FIO_INVALID_FILE;
    }

    time    = Data.getDim(0).getSize();
    value   = Data.getDim(1).getSize();
    columns = Data.getDim(2).getSize();
    rows    = Data.getDim(3).getSize();

    std::snprintf(buffer_string2, WSXM_MAXCHARS, "%zu", columns);
    header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_COLUMNS, buffer_string2);
    std::snprintf(buffer_string2, WSXM_MAXCHARS, "%zu", rows);
    header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_ROWS, buffer_string2);

    header.setAsString(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_DATA_TYPE, dataType);

    // file type checks
    auto endsWith = [](const char* s, const char* suf) {
        size_t ls = std::strlen(s), lq = std::strlen(suf);
        if (ls < lq) return false;
        return std::strncmp(s + ls - lq, suf, lq) == 0;
    };

    if ((value == 1 && endsWith(output, ".gsi"))) {
        std::cout << "nc2top:\tInput file is not CITS but SxM!!!\n";
        return FIO_INVALID_FILE;
    }
    if ((time == 1 && endsWith(output, ".mpp"))) {
        std::cout << "nc2top:\tInput file is not MPP but SxM!!!\n";
        return FIO_INVALID_FILE;
    }
    if ((value > 1 && endsWith(output, ".top"))) {
        if (argn == 2 + argnumoffset) {
            ClearString(output);
            std::strncat(output, argv[argn - 1], int(std::strlen(argv[argn - 1])) - 2);
            std::strncat(output, "gsi", 3);
            OUTPUT << "nc2top:\tInput file is not top but CITS! Outputfile = " << output << "\n";
        } else {
            OUTPUT << "nc2top:\tAttention: Input file is not TOP but CITS!!!\n";
        }
    }
    if ((time > 1 && endsWith(output, ".top"))) {
        if (argn == 2 + argnumoffset) {
            ClearString(output);
            std::strncat(output, argv[argn - 1], int(std::strlen(argv[argn - 1])) - 2);
            std::strncat(output, "mpp", 3);
            OUTPUT << "nc2top:\tInput file is not top but MPP! Outputfile = " << output << "\n";
        } else {
            OUTPUT << "nc2top:\tAttention: Input file is not TOP but MPP!!!\n";
        }
    }
    if (value > 999 || time > 999) {
        std::cout << "nc2top:\tToo many Images!!!\n";
        return FIO_INVALID_FILE;
    }

    // Header: General Info
    OUTPUT << "nc2top:\tstart creating header\n";
    OUTPUT << "nc2top:\tworking in WSxM header section General Info\n";
    header.setAsString(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_ACQ_CHANNEL, "TOPO");

    {
        std::string instType;
        bool foundInst = false;
        getScalarString("InstrumentType", instType, foundInst);
        if (foundInst) {
            header.setAsString(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_HEAD_TYPE, instType);
        } else {
            OUTPUT << "nc2top:\tdid not find attribute InstrumentType; assume STM\n";
            header.setAsString(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_HEAD_TYPE, "STM");
        }
    }

    // Z_Amplitude
    ClearString(z_ampl);
    if (hasVar("rangez")) {
        OUTPUT << "nc2top:\tfound variable rangez\n";
        if (!GetUnit(unit, getVar("rangez"))) {
            OUTPUT << "nc2top:\tdid not find unit in rangez; assume a.u.\n";
            SetUnit(z_ampl, "a.u.", 1.0);
        } else {
            double rz = 1.0;
            try { getVar("rangez").getVar(&rz); } catch (...) { rz = 1.0; }
            SetUnit(z_ampl, unit, rz);
        }
    } else {
        OUTPUT << "nc2top:\tdid not find variable rangez; assume a.u.\n";
        SetUnit(z_ampl, "a.u.", 1.0);
    }
    ReplaceChar(z_ampl);

    // dz
    ClearString(unit);
    if (!hasVar("dz")) {
        OUTPUT << "nc2top:\tdz not found. Assuming dz=1\n";
        dz = 1.0;
    } else {
        double dzval = 1.0;
        try { getVar("dz").getVar(&dzval); } catch (...) {}
        dz = dzval;

        if (time > 1) {
            GetUnit(unit, getVar("rangez"));
            if (!std::strcmp(unit, "pA")) dz *= 1000.;
            if (!std::strcmp(unit, "nm")) dz /= 10.;
            if (!std::strcmp(unit, "um")) dz /= 10000.;
            if (!std::strcmp(unit, "mm")) dz /= 10000000.;
        }
    }

    // Maxmins list
    std::vector<float> rampdata(value, 0.0f);
    OUTPUT << "nc2top:\tworking in WSxM header section Maxmins list\n";

    char inumber[4];
    char outstring[WSXM_MAXCHARS];
    char cBuf[WSXM_MAXCHARS];

    if (value > 1) {
        std::snprintf(cBuf, 30, "%zu", value);
        header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_POINTS_PER_IV, cBuf);
    }

    NcType type = Data.getType();
    double minsd = 0.0;
    double maxsd = 0.0;

    auto read_slab_double = [&](size_t t, size_t v, std::vector<double>& slab) {
        std::vector<size_t> start{t, v, 0, 0};
        std::vector<size_t> count{1, 1, columns, rows};
        Data.getVar(start, count, slab.data());
    };
    auto read_slab_float = [&](size_t t, size_t v, std::vector<float>& slab) {
        std::vector<size_t> start{t, v, 0, 0};
        std::vector<size_t> count{1, 1, columns, rows};
        Data.getVar(start, count, slab.data());
    };
    auto read_slab_short = [&](size_t t, size_t v, std::vector<short>& slab) {
        std::vector<size_t> start{t, v, 0, 0};
        std::vector<size_t> count{1, 1, columns, rows};
        Data.getVar(start, count, slab.data());
    };

    if (type == ncFloat) {
        std::vector<float> slab(rows * columns);
        for (size_t i = 0; i < value; ++i) {
            read_slab_float(0, i, slab);
            minsd = maxsd = static_cast<double>(slab[0]);
            for (float fv : slab) {
                double d = static_cast<double>(fv);
                if (d < minsd) minsd = d;
                if (d > maxsd) maxsd = d;
            }
            if (value > 1) {
                itoc(static_cast<int>(i), inumber);
                std::snprintf(cBuf, 40, "%f", maxsd);
                std::snprintf(outstring, 40, "Image %c%c%c maximum spectroscopy data",
                              inumber[0], inumber[1], inumber[2]);
                header.addValue(IMAGE_HEADER_MAXMINSLIST, outstring, cBuf);

                std::snprintf(outstring, 40, "Image %c%c%c minimum spectroscopy data",
                              inumber[0], inumber[1], inumber[2]);
                std::snprintf(cBuf, 40, "%f", minsd);
                header.addValue(IMAGE_HEADER_MAXMINSLIST, outstring, cBuf);
            }
        }
    } else if (type == ncDouble) {
        std::vector<double> slab(rows * columns);
        for (size_t i = 0; i < value; ++i) {
            read_slab_double(0, i, slab);
            minsd = maxsd = slab[0];
            for (double d : slab) {
                if (d < minsd) minsd = d;
                if (d > maxsd) maxsd = d;
            }
            if (value > 1) {
                itoc(static_cast<int>(i), inumber);
                std::snprintf(cBuf, 40, "%f", maxsd);
                std::snprintf(outstring, 40, "Image %c%c%c maximum spectroscopy data",
                              inumber[0], inumber[1], inumber[2]);
                header.addValue(IMAGE_HEADER_MAXMINSLIST, outstring, cBuf);

                std::snprintf(outstring, 40, "Image %c%c%c minimum spectroscopy data",
                              inumber[0], inumber[1], inumber[2]);
                std::snprintf(cBuf, 40, "%f", minsd);
                header.addValue(IMAGE_HEADER_MAXMINSLIST, outstring, cBuf);
            }
        }
    } else if (type == ncShort) {
        std::vector<short> slab(rows * columns);
        read_slab_short(0, 0, slab);
        minsd = maxsd = static_cast<double>(slab[0]);
        for (size_t i = 0; i < value; ++i) {
            for (size_t j = 0; j < time; ++j) {
                read_slab_short(j, i, slab);
                for (short s : slab) {
                    double d = static_cast<double>(s);
                    if (d < minsd) minsd = d;
                    if (d > maxsd) maxsd = d;
                }
                if (value > 1) {
                    itoc(static_cast<int>(i), inumber);
                    std::snprintf(cBuf, 40, "%f", maxsd * dz);
                    std::snprintf(outstring, 40, "Image %c%c%c maximum spectroscopy data",
                                  inumber[0], inumber[1], inumber[2]);
                    header.addValue(IMAGE_HEADER_MAXMINSLIST, outstring, cBuf);

                    std::snprintf(outstring, 40, "Image %c%c%c minimum spectroscopy data",
                                  inumber[0], inumber[1], inumber[2]);
                    std::snprintf(cBuf, 40, "%f", minsd * dz);
                    header.addValue(IMAGE_HEADER_MAXMINSLIST, outstring, cBuf);
                }
            }
        }
    }

    if (value <= 1) {
        ClearString(z_ampl);
        ClearString(unit);
        if (hasVar("dz")) {
            std::snprintf(z_ampl, WSXM_MAXCHARS, "%f", maxsd * dz);
            header.addValue(IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MAXIMUM, z_ampl);

            ClearString(z_ampl);
            std::snprintf(z_ampl, WSXM_MAXCHARS, "%f", minsd * dz);
            header.addValue(IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MINIMUM, z_ampl);
        }

        if (time > 1) {
            ClearString(z_ampl);
            std::snprintf(z_ampl, 40, "%i", (int)minsd);
            header.addValue(IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MINIMUM_DAC, z_ampl);
            std::snprintf(z_ampl, 40, "%i", (int)maxsd);
            header.addValue(IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_MAXIMUM_DAC, z_ampl);
        }

        ClearString(z_ampl);
        SetUnit(z_ampl, unit, (maxsd - minsd) * dz);
    }
    header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_Z_AMPLITUDE, z_ampl);

    // Ramp values
    if (value > 1) {
        OUTPUT << "nc2top:\tworking in WSxM header section Spectroscopy images ramp value list\n";
        if (hasVar("value")) {
            auto rampVar = getVar("value");
            if (rampVar.getDimCount() == 1 && rampVar.getDim(0).getSize() == value) {
                try { rampVar.getVar(rampdata.data()); } catch (...) {}
            }
        }
        for (size_t i = 0; i < value; ++i) {
            itoc(static_cast<int>(i), inumber);
            std::snprintf(outstring, 40, "Image %c%c%c", inumber[0], inumber[1], inumber[2]);
            std::snprintf(cBuf, 40, "%f V", rampdata[i]);
            header.addValue(IMAGE_HEADER_RAMPVALUES, outstring, cBuf);
        }
        OUTPUT << "nc2top:\tWSxM header section Spectroscopy images ramp value list written\n";
    }

    // Movie header
    if (time > 1) {
        NcVar scantime = getVar("time");
        if (!scantime.isNull() && scantime.getDimCount() == 1 && scantime.getDim(0).getSize() == time) {
            std::vector<double> times(time);
            try { scantime.getVar(times.data()); } catch (...) { std::fill(times.begin(), times.end(), 0.0); }
            for (size_t i = 0; i < time; ++i) {
                itoc(static_cast<int>(i), inumber);
                std::snprintf(outstring, WSXM_MAXCHARS, "Frame 0%s", inumber);
                std::snprintf(cBuf, WSXM_MAXCHARS, "%f sec", times[i]);
                header.addValue(IMAGE_HEADER_FRAMES, outstring, cBuf);
            }
            header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_TOTALTIME, cBuf);
        }
        std::snprintf(outstring, WSXM_MAXCHARS, "%zu", time);
        header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_NUM_FRAMES, outstring);
        header.addValue(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_PROCESSES, "plane");
        OUTPUT << "nc2top:\tWSxM header section Frame Synchronization written\n";
    }

    // Control
    OUTPUT << "nc2top:\tworking in WSxM header section Control\n";
    ClearString(buffer_string2);
    if (hasVar("rangex")) {
        double rx = 0.0; getVar("rangex").getVar(&rx);
        SetUnit(buffer_string2, "AA", rx);
    } else {
        SetUnit(buffer_string2, "a.u.", 1.0);
    }
    ReplaceChar(buffer_string2);
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_X_AMPLITUDE, buffer_string2);

    ClearString(buffer_string2);
    if (hasVar("rangey")) {
        double ry = 0.0; getVar("rangey").getVar(&ry);
        SetUnit(buffer_string2, "AA", ry);
    } else {
        SetUnit(buffer_string2, "a.u.", 1.0);
    }
    ReplaceChar(buffer_string2);
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Y_AMPLITUDE, buffer_string2);

    buffer_double = 0.0;
    ClearString(buffer_string2);
    SetUnit(buffer_string2, "V", buffer_double);

    auto setUnitFrom = [&](const char* varname, const char* unitStr, const char* logname) -> bool {
        if (hasVar(varname)) {
            double v = 0.0; getVar(varname).getVar(&v);
            SetUnit(buffer_string2, unitStr, v);
            OUTPUT << "nc2top:\toverwrite with " << logname << ": " << v << " " << unitStr << "\n";
            return true;
        }
        return false;
    };

    if (!setUnitFrom("dsp_itunnel", "nA", "dsp_itunnel"))
    if (!setUnitFrom("sranger_hwi_current_set_point", "nA", "sranger_hwi_current_set_point"))
    if (!setUnitFrom("sranger_hwi_voltage_set_point", "V", "sranger_hwi_voltage_set_point"))
    if (!setUnitFrom("sranger_mk2_hwi_mix0_current_set_point", "nA", "sranger_mk2_hwi_mix0_current_set_point")) {
        SetUnit(buffer_string2, "V", 0.0);
    }

    ReplaceChar(buffer_string2);
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_SET_POINT, buffer_string2);

    // bias
    ClearString(buffer_string2);
    if (hasVar("dsp_utunnel")) {
        double v = 0.0; getVar("dsp_utunnel").getVar(&v);
        SetUnit(buffer_string2, "nA", v);
        OUTPUT << "nc2top:\tUse old dsp_utunnel: " << v << " V\n";
    }
    if (hasVar("sranger_hwi_bias")) {
        double v = 0.0; getVar("sranger_hwi_bias").getVar(&v);
        SetUnit(buffer_string2, "V", v);
        OUTPUT << "nc2top:\toverwrite with sranger_hwi_bias: " << v << " V\n";
    }
    if (hasVar("sranger_mk2_hwi_bias")) {
        double v = 0.0; getVar("sranger_mk2_hwi_bias").getVar(&v);
        SetUnit(buffer_string2, "V", v);
        OUTPUT << "nc2top:\toverwrite with sranger_mk2_hwi_bias: " << v << " V\n";
    }
    ReplaceChar(buffer_string2);
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_BIAS, buffer_string2);

    // scan direction
    ClearString(buffer_string2);
    if (hasVar("spm_scancontrol")) {
        std::string s;
        try {
            auto var = getVar("spm_scancontrol");
            if (var.getType() == ncString) {
                // could be NC_STRING scalar or vector
                size_t total = 1;
                if (var.getDimCount() == 1) total = var.getDim(0).getSize();
                std::vector<std::string> tmp(total);
                var.getVar(tmp.data());
                s = tmp.empty() ? std::string() : tmp[0];
            } else if (var.getType() == ncChar && var.getDimCount() == 1) {
                size_t L = var.getDim(0).getSize();
                s.assign(L, '\0');
                var.getVar(s.data());
            }
        } catch (...) {}
        if (!s.empty()) {
            std::strncpy(buffer_string2, s.c_str(), WSXM_MAXCHARS);
            OUTPUT << "nc2top:\tfound attribute scan direction: " << buffer_string2 << "\n";
            ReplaceChar(buffer_string2);
            if (time <= 1) {
                header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_SCAN_DIRECTION, buffer_string2);
            }
        }
    }

    // Offsets
    ClearString(buffer_string2);
    if (hasVar("offsetx")) {
        double v = 0.0; getVar("offsetx").getVar(&v);
        SetUnit(buffer_string2, "AA", v);
    } else {
        SetUnit(buffer_string2, "a.u.", 0.0);
    }
    ReplaceChar(buffer_string2);
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_X_OFFSET, buffer_string2);

    ClearString(buffer_string2);
    if (hasVar("offsety")) {
        double v = 0.0; getVar("offsety").getVar(&v);
        SetUnit(buffer_string2, "AA", v);
    } else {
        SetUnit(buffer_string2, "a.u.", 0.0);
    }
    ReplaceChar(buffer_string2);
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Y_OFFSET, buffer_string2);

    // Z Gain default
    header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_Z_GAIN, "1.0");

    // Rotation
    ClearString(buffer_string2);
    if (hasVar("alpha")) {
        double v = 0.0; getVar("alpha").getVar(&v);
        SetUnit(buffer_string2, "Deg", v);
        ReplaceChar(buffer_string2);
        header.addValue(IMAGE_HEADER_CONTROL, IMAGE_HEADER_CONTROL_ROTATION, buffer_string2);
    }
    OUTPUT << "nc2top:\tWSxM header section Control written\n";

    // Dump global attributes
    OUTPUT << "nc2top:\tnow dumping netcdf global attributes to WSxM header\n";
    for (const auto& akv : nc->getAtts()) {
        const std::string& aname = akv.first;
        const NcGroupAtt& att = akv.second;
        ClearString(buffer_string1);
        ClearString(buffer_string2);

        std::strncpy(buffer_string1, aname.c_str(), WSXM_MAXCHARS - 1);

        bool gotString = false;
        
        try {
                std::string sval;
                att.getValues(sval);
                std::strncpy(buffer_string2, sval.c_str(), WSXM_MAXCHARS - 1);
                gotString = true;
        } catch (...) {}
        
        if (!gotString) {
            try {
                double d = 0.0;
                att.getValues(&d);
                std::snprintf(buffer_string2, WSXM_MAXCHARS, "%.2f", d);
                gotString = true;
            } catch (...) {}
        }
        
        if (!gotString) {
            std::strncpy(buffer_string2, "(unprintable attribute)", WSXM_MAXCHARS - 1);
        }
        
        KillSpace(buffer_string2);
        header.setAsString("NetCDF Attributes (global)", buffer_string1, buffer_string2);
    }

    // Dump netCDF variables (metadata)
    OUTPUT << "nc2top:\tnow dumping netcdf variables to WSxM header\n";
    for (const auto& vkv : nc->getVars()) {
        const std::string& vname = vkv.first;
        const NcVar& vp = vkv.second;

        ClearString(buffer_string1);
        ClearString(buffer_string2);
        ClearString(unit);

        std::strncpy(buffer_string1, vname.c_str(), WSXM_MAXCHARS - 1);

        if (vp.getType() == ncChar && vp.getDimCount() == 1) {
            size_t L = vp.getDim(0).getSize();
            std::string s(L, '\0');
            try { vp.getVar(s.data()); } catch (...) { s.clear(); }
            // convert newlines
            std::string accum;
            accum.reserve(s.size());
            for (char c : s) {
                if (c == '\n') accum += "\r\n";
                else if (c != '\0') accum.push_back(c);
            }
            std::strncpy(buffer_string2, accum.c_str(), WSXM_MAXCHARS - 1);
        } else if (vp.getDimCount() == 0) {
            bool hasUnit = false;
            /*if (GetUnit(unit, vkv.second)) {
              hasUnit = true;
            } else {
              hasUnit = false;
            }*/
            //auto att = vp.getAtt("var_unit");
            //auto attUnit = vp.getAtt("unit");
            //auto att = vp.getAtt("unit");
            //if (!att.isNull() && att.getType() == ncString) {
            //  try { att.getValues(unit); hasUnit = true; } catch (...) {}
            //}
            double d = 0.0;
            try { vp.getVar(&d); } catch (...) {}
            if (hasUnit) {
                if (unit == "1") {
                    std::snprintf(buffer_string2, WSXM_MAXCHARS, "%.2f", d);
                } else if (unit == "AA") {
                    std::snprintf(buffer_string2, WSXM_MAXCHARS, "%.2f %c", d, 197);
                } else if (unit == "deg" || unit == "Deg" || unit == "Grad") {
                    std::snprintf(buffer_string2, WSXM_MAXCHARS, "%.2f %c", d, 176);
                } else {
                    std::snprintf(buffer_string2, WSXM_MAXCHARS, "%.2f %s", d, unit);
                }
            } else {
                std::snprintf(buffer_string2, WSXM_MAXCHARS, "%.2f", d);
            }
            ReplaceChar(buffer_string2);
        } else {
            std::strncpy(buffer_string2, "Not able to dump variable", WSXM_MAXCHARS - 1);
        }
        
        KillSpace(buffer_string2);
        header.setAsString("NetCDF Variables", buffer_string1, buffer_string2);
        if (!std::strcmp(buffer_string1, "comment")) {
            header.setAsString(IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_COMMENTS, buffer_string2);
        }
    }

    if (time > 1) {
        header.setAsString(IMAGE_HEADER_GENERAL_INFO, IMAGE_HEADER_GENERAL_INFO_DATA_TYPE, "double");
    }
    header.setAsString(IMAGE_HEADER_MISC_INFO, IMAGE_HEADER_MISC_INFO_SAVEDWITH, "nc2top (netcdf-cxx4)");

    // Write header (text file)
    {
        std::ofstream ofs(output, std::ios::out | std::ios::trunc);
        if (!ofs) {
            std::cout << "nc2top:\tfailed to open destination file\n";
            return FIO_OPEN_ERR;
        }
        if (value > 1) {
            header.write(ofs, "CITS File");
        } else if (time > 1) {
            header.write(ofs, "SPM Movie");
        } else {
            header.write(ofs, nullptr);
        }
    }

    OUTPUT << "nc2top:\tWSxM header written succesfully\n";

    // Write Binary Data to output file
    if (value > 1) {
        double topobias = 1.0;
        if (hasVar("sranger_hwi_bias")) {
            getVar("sranger_hwi_bias").getVar(&topobias);
        } else if (hasVar("sranger_mk2_hwi_bias")) {
            getVar("sranger_mk2_hwi_bias").getVar(&topobias);
        } else {
            OUTPUT << "nc2top:\tTopobias set to default = 1V\n";
        }
        if (WriteData_cits(output, Data, rampdata, topobias) == 1) return 1;
    } else if (time > 1) {
        if (WriteData_movie(output, Data, dz) == 1) return 1;
    } else {
        if (WriteData_topo(output, Data) == 1) return 1;
    }

    return FIO_OK;
}
