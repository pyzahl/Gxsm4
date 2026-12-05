#pragma once

#include "WSxM_header.hpp"
#include <netcdf>
#include <string>
#include <string_view>
#include <vector>
#include <cstdint>
#include <optional>
#include <iostream>
#include <memory>

#ifndef WSXM_MAXCHARS
#define WSXM_MAXCHARS 1000
#endif

inline constexpr int IS_PICO_AMP = 100;

// Make these macros so they can concatenate with literals like UTF8_MU "m"
#define UTF8_MU        "\xC2\xB5"
#define UTF8_ANGSTROEM "\xC3\x85"

inline bool g_verbose = false;
#define OUTPUT if (g_verbose) std::cout

struct UnitsTable {
    const char* alias;
    const char* s;
    const char* pss;
    const double fac;
    const char* prec1;
    const char* prec2;
};

extern UnitsTable XsmUnitsTable[];

void SetUnit(char* sValue, const char* sUnit, double dValue, double dFactor = 1.0);
void ReplaceChar(char* str, char oldpiece = ',', char newpiece = '.');
void SeparateLine(char* sInput, char* sOutput, char cSeparator = 10);
void ClearString(char* sInput);
void KillSpace(char* sInput);
void itoc(int x, char* sChar);

// netCDF helpers in C++4 API
bool GetUnit(char* unit, const netCDF::NcVar& var);

// Data writers (binary) using std::ofstream internally
int WriteData_cits(const std::string& outPath, const netCDF::NcVar& data, const std::vector<float>& ramp, double Vbias);
int WriteData_topo(const std::string& outPath, const netCDF::NcVar& data);
int WriteData_movie(const std::string& outPath, const netCDF::NcVar& data, double dz);
