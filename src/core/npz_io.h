#pragma once

#include "core/region_table.h"

#include <filesystem>

namespace uv::core {

/**
 * Save a FlatfieldAssetData as a NumPy-compatible .npz archive (NPY v1.0,
 * compressed ZIP, no pickle) 100% interoperable with Python flatfield.save_asset().
 */
void save_flatfield_npz(const std::filesystem::path& path, const FlatfieldAssetData& asset);

/**
 * Load a FlatfieldAssetData from a NumPy .npz archive (v1 or v2) with strict
 * member, NPY v1.0 header, dtype, shape, and byte-length validation.
 */
FlatfieldAssetData load_flatfield_npz(const std::filesystem::path& path,
                                      size_t max_entries = 4096 * 4096);

}  // namespace uv::core
