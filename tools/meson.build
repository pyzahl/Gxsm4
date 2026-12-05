project(
  'nc2top',
  'cpp',
  version: '1.0.0',
  default_options: [
    'warning_level=3',
    'cpp_std=c++20',
    # 'b_lto=true', # optional
  ],
)

netcdf_cxx_dep = dependency('netcdf-cxx4', required: false)
if not netcdf_cxx_dep.found()
  netcdf_cxx_dep = dependency('netcdf-cxx', required: false)
endif
if not netcdf_cxx_dep.found()
  netcdf_cxx_dep = dependency('netcdf_cxx4', required: false) # some distros
endif
if not netcdf_cxx_dep.found()
  error('Could not find netCDF C++4 (pkg-config name: netcdf-cxx4). Install libnetcdf-cxx4-dev or equivalent.')
endif

inc = include_directories('.')

sources = [
  'nc2top.cpp',
  'WSxM_header.cpp',
]

executable(
  'nc2top',
  sources,
  include_directories: inc,
  dependencies: [netcdf_cxx_dep],
  install: true,
)

summary({
  'netCDF C++4': netcdf_cxx_dep.found(),
}, section: 'Dependencies')
