#pragma once

#include <string>
#include <string_view>
#include <vector>
#include <ostream>
#include <sstream>
#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstring> // for std::strlen in edge cases

#ifndef WSXM_MAXCHARS
#define WSXM_MAXCHARS 1000
#endif

// Constants and section/label names (unchanged)
#define IMAGE_HEADER_VERSION "1.0 (April 2000)"
#define IMAGE_HEADER_SIZE_TEXT "Image header size: "
#define IMAGE_HEADER_END_TEXT "Header end"
#define TEXT_COPYRIGHT_NANOTEC "WSxM file copyright Nanotec Electronica\r\n"
#define STM_IMAGE_FILE_ID  "SxM Image file\r\n"
#define CITS_IMAGE_FILE_ID "CITS Image file\r\n"

#define IMAGE_HEADER_GENERAL_INFO "General Info"
#define IMAGE_HEADER_GENERAL_INFO_NUM_COLUMNS "Number of columns"
#define IMAGE_HEADER_GENERAL_INFO_NUM_ROWS "Number of rows"
#define IMAGE_HEADER_GENERAL_INFO_Z_AMPLITUDE "Z Amplitude"
#define IMAGE_HEADER_GENERAL_INFO_ACQ_CHANNEL "Acquisition channel"
#define IMAGE_HEADER_GENERAL_INFO_HEAD_TYPE "Head type"
#define IMAGE_HEADER_GENERAL_INFO_DATA_TYPE "Image Data Type"

#define IMAGE_HEADER_GENERAL_INFO_POINTS_PER_IV "Number of points per ramp"
#define IMAGE_HEADER_GENERAL_INFO_I_AMPLITUDE "Current Amplitude"

#define IMAGE_HEADER_GENERAL_INFO_LINES "Number of lines"
#define IMAGE_HEADER_GENERAL_INFO_POINTS "Number of points"
#define IMAGE_HEADER_GENERAL_INFO_X_TEXT "X axis text"
#define IMAGE_HEADER_GENERAL_INFO_X_UNIT "X axis unit"
#define IMAGE_HEADER_GENERAL_INFO_Y_TEXT "Y axis text"
#define IMAGE_HEADER_GENERAL_INFO_Y_UNIT "Y axis unit"

#define IMAGE_HEADER_MISC_INFO "Miscellaneous"
#define IMAGE_HEADER_MISC_INFO_MAXIMUM "Maximum"
#define IMAGE_HEADER_MISC_INFO_MINIMUM "Minimum"
#define IMAGE_HEADER_MISC_INFO_MAXIMUM_DAC "Maximum DAC"
#define IMAGE_HEADER_MISC_INFO_MINIMUM_DAC "Minimum DAC"
#define IMAGE_HEADER_MISC_INFO_COMMENTS "Comments"
#define IMAGE_HEADER_MISC_INFO_VERSION "Version"
#define IMAGE_HEADER_MISC_INFO_SAVEDWITH "Saved with version"
#define IMAGE_HEADER_MISC_INFO_FIRST "First Forward"

#define IMAGE_HEADER_CONTROL "Control"
#define IMAGE_HEADER_CONTROL_X_AMPLITUDE "X Amplitude"
#define IMAGE_HEADER_CONTROL_Y_AMPLITUDE "Y Amplitude"
#define IMAGE_HEADER_CONTROL_SET_POINT "Set point"
#define IMAGE_HEADER_CONTROL_Z_GAIN "Z Gain"
#define IMAGE_HEADER_CONTROL_BIAS "Topography Bias"
#define IMAGE_HEADER_CONTROL_X_FREQUENCY "X-Frequency"
#define IMAGE_HEADER_CONTROL_X_OFFSET "X Offset"
#define IMAGE_HEADER_CONTROL_Y_OFFSET "Y Offset"
#define IMAGE_HEADER_CONTROL_ROTATION "Rotation"
#define IMAGE_HEADER_CONTROL_SCAN_DIRECTION "Direction"

#define IMAGE_HEADER_HEADS "Head Settings"
#define IMAGE_HEADER_HEADS_X_CALIBRATION "X Calibration"
#define IMAGE_HEADER_HEADS_Y_CALIBRATION "Y Calibration"
#define IMAGE_HEADER_HEADS_Z_CALIBRATION "Z Calibration"
#define IMAGE_HEADER_HEADS_PREAMP_GAIN "Preamp Gain"

#define IMAGE_HEADER_CURRENTIMAGE "Current images bias list"
#define IMAGE_HEADER_CURRENTIMAGE_IMAGE "Image"
#define IMAGE_HEADER_MAXMINSLIST "maxmins list"

#define IMAGE_HEADER_RAMPVALUES "Spectroscopy images ramp value list"
#define IMAGE_HEADER_FRAMES "Frames Synchronization"
#define IMAGE_HEADER_GENERAL_INFO_NUM_FRAMES "Number of Frames"
#define IMAGE_HEADER_GENERAL_INFO_TOTALTIME "Total Time"
#define IMAGE_HEADER_GENERAL_INFO_PROCESSES  "Image processes"

// File IDs (metadata for typed writes)
struct FileIdStruc {
    int index;
    const char* name;
    const char* aliasname;
    const char* fileidtag;
    const char* suffix;
    const char* option;
};

extern FileIdStruc FileId[]; // defined in .cpp

// Modern C++ header representation
class WSxMHeader {
public:
    struct Field {
        std::string title;
        std::string label;
        std::string value;
    };

    void clear();
    void addValue(std::string_view title, std::string_view label, std::string_view value);
    void setAsString(std::string_view title, std::string_view label, std::string_view value);
    void setAsInt(std::string_view title, std::string_view label, int v);
    void setAsFloating(std::string_view title, std::string_view label, double v);

    // Write header. If typeName (e.g. "CITS File") is provided, its id-tag replaces STM_IMAGE_FILE_ID.
    // The byte-level output is identical to the legacy format.
    void write(std::ostream& os, const char* typeName = nullptr) const;

    // Convenience alias for addValue to match older names
    void setAsString(const char* title, const char* label, char* value) {
        setAsString(title, label, std::string_view(value ? value : ""));
    }

    const std::vector<Field>& fields() const { return m_fields; }

private:
    std::vector<Field> m_fields;

    static std::string escape(std::string s);
    static void removeLeftRightSpaces(std::string& s);

    // Deterministic bubble sort by title then label to preserve legacy order
    void sortLegacyOrder() const;

    // Render the “body” (everything after the first two lines) into a string
    std::string renderBody() const;

    // Compute full header size (in bytes) that must be written after IMAGE_HEADER_SIZE_TEXT.
    // This includes: copyright + id-tag + size line + CRLF + body.
    static int calcHeaderSizeStable(int basePrefixLen, const std::string& body);
};

