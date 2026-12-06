#include "FHE_Unit.h"
namespace SSD_Components
{
	sim_time_type FHE_Unit::Add_latency_per_poly = 128;
	sim_time_type FHE_Unit::Mul_latency_per_poly = 0;
	unsigned int  FHE_Unit::Poly_size_in_byte = 1024;
	unsigned int  FHE_Unit::Unit_count = 1;
	std::vector<sim_time_type> FHE_Unit::busy_until;
}
