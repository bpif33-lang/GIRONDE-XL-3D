!                     ************************
                      SUBROUTINE USER_BED_INIT
!                     ************************
!
     &(NUMSTRAT,NPOIN,NSICLA,ESTRATUM,RATIO_INIT)
!
!***********************************************************************
! GAIA
!***********************************************************************
!
! Lecture des couches SEDMIX et TM dans le geo pour la définition de la 
! répartition initiale du mélange (RATIO_INIT) et des épaisseurs de 
! couches (aussi selon zone géographique/position du BV).
! NB: RATIO_INIT a été corrigé par rapport à la version RE45.
!
!***********************************************************************
!
!~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
!>@param[in]     NPOIN      Number of points
!>@param[in]     NSICLA     Number of sediment classes
!>@param[in]     NUMSTRAT   Number of initial physical layers
!>@param[in,out] ESTRATUM   Thickness of initial layers
!>@param[in,out] RATIO_INIT Initial ratio of sediment classes
!~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
!
      USE BIEF
!      USE DECLARATIONS_GAIA, ONLY: AVA0,SED_THICK,ZF,PRIVE
	   USE DECLARATIONS_GAIA, ONLY: AVA0,SED_THICK,GAI_FILES,GAIGEO
	   USE DECLARATIONS_TELEMAC3D, ONLY : X,Y
      USE DECLARATIONS_SPECIAL
      IMPLICIT NONE
!
!!-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
      INTEGER,         INTENT(IN)   :: NUMSTRAT,NPOIN,NSICLA
      DOUBLE PRECISION,INTENT(INOUT):: ESTRATUM(NUMSTRAT,NPOIN)
      DOUBLE PRECISION,INTENT(INOUT):: RATIO_INIT(NSICLA,NUMSTRAT,NPOIN)
!
!!-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
      INTEGER            :: IPOIN,ICLA,ISTRAT
	  DOUBLE PRECISION TME(NPOIN),SEDM(NPOIN)
	   CHARACTER*16 NAME,NAME2
		    LOGICAL OK
	  
!	     CALL BIEF_ALLVEC(1,SEDMIX,'SEDMIX  ',2,1,2,MESH)
!        ALLOCATE(W(NPOIN),STAT=ERR)
       NAME= 'TM              ' 
	   NAME2='SEDMIX5         ' 
!
!!-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
!     REMOVE THIS RETURN IF YOU WANT TO ENTER INTO THIS USER SUBROUTINE
!      IF (.TRUE.) RETURN
!
!!-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
!
!======================================================================!
!
!     Lecture des couches TM et SEDMIX (geo)
        print *, 'coucou init compo'
           CALL READ_BIN_2D
     &     (TME,NAME,0.d0,GAI_FILES(GAIGEO)%LU,
     &	        'SERAFIN ',NPOIN,OK,0.d0)
	 
	       CALL READ_BIN_2D
     &     (SEDM,NAME2,0.d0,GAI_FILES(GAIGEO)%LU,
     &	        'SERAFIN ',NPOIN,OK,0.d0)
!	  
      IF (.FALSE.) THEN
!       USER CAN CHANGE THE THICKNESS OF SEDIMENT HERE
!       (REPLACES SUBROUTINE NOEROD)
!       GRADED SEDIMENT: USER CAN DEFINE AN INITIAL STRATIFICATION
!       DEFINED BY LAYER THICKNESS AND COMPOSITION FOR EACH STRATUM
!
!       POROSITY IS DEFINED (KEYWORD) FOR STRATUMS.
!       THE VALUE FOR THE FIRST STRATUM IS COPIED IN
!       THE FIRST TWO NUMERICAL LAYERS (ACTIVE LAYER + FIRST STRATUM)
        DO IPOIN=1,NPOIN
          DO ISTRAT=1,NUMSTRAT
!           DEFAULT CASE: ALL STRATUMS HAVE SAME THICKNESS.
!           THIS CAN BE CHANGED BY USER
            ESTRATUM(ISTRAT,IPOIN) = SED_THICK(ISTRAT)
!           DEFAULT CASE: ALL STRATUMS HAVE SAME COMPOSITION.
!           THIS CAN BE CHANGED BY USER
            DO ICLA=1,NSICLA
              RATIO_INIT(ICLA,ISTRAT,IPOIN) = AVA0(ICLA)
            ENDDO
          ENDDO
        ENDDO
      ENDIF
!
! Répartition sables/vases (RATIO_INIT)
!
          DO IPOIN=1,NPOIN
		         if (SEDM(ipoin).lt.0.d0) SEDM(ipoin)=0.d0
				 if (SEDM(ipoin).gt.100.d0) SEDM(ipoin)=100.d0
!		  print *,ipoin,SEDM(ipoin)			 	
			 
         	     ! Répartition par défaut (sables 1 + vases)
				 DO ISTRAT=1,NUMSTRAT
				  RATIO_INIT(1,ISTRAT,IPOIN)= 1.d0-SEDM(ipoin)/100.d0
                  RATIO_INIT(2,ISTRAT,IPOIN)= 0.
				  RATIO_INIT(3,ISTRAT,IPOIN)= SEDM(ipoin)/200.d0
				  RATIO_INIT(4,ISTRAT,IPOIN)= SEDM(ipoin)/200.d0
			     ENDDO
				 
				 ! Zone Garonne amont (sables 2 + vases)
				 if (Y(ipoin).lt.6396000) then			 	
			      DO ISTRAT=1,NUMSTRAT
				   RATIO_INIT(1,ISTRAT,IPOIN)= 0
                   RATIO_INIT(2,ISTRAT,IPOIN)= 1.d0-SEDM(ipoin)/100.d0
				   RATIO_INIT(3,ISTRAT,IPOIN)= SEDM(ipoin)/200.d0
				   RATIO_INIT(4,ISTRAT,IPOIN)= SEDM(ipoin)/200.d0
			      ENDDO
				 endif
				 
				 ! Zone Dordogne amont (sables 2 + vases)
				 if (X(ipoin).gt.460000) then			 		
			      DO ISTRAT=1,NUMSTRAT
				   RATIO_INIT(1,ISTRAT,IPOIN)= 0
                   RATIO_INIT(2,ISTRAT,IPOIN)= 1.d0-SEDM(ipoin)/100.d0
				   RATIO_INIT(3,ISTRAT,IPOIN)= SEDM(ipoin)/200.d0
				   RATIO_INIT(4,ISTRAT,IPOIN)= SEDM(ipoin)/200.d0
				  ENDDO
				 endif
      ENDDO
!	
! Définition de l'épaisseur des couches de sédiments (consolidation)
!
        DO IPOIN=1,NPOIN
		
		   ! Par défaut sur le domaine (consolidation minimale)
		   ESTRATUM(1,IPOIN) = 0.0D0
		   ESTRATUM(2,IPOIN) = 0.0D0
		   ESTRATUM(3,IPOIN) = 0.0D0
		   ESTRATUM(4,IPOIN) = 0.0D0
		   ESTRATUM(5,IPOIN) = 0.05D0
		   ESTRATUM(6,IPOIN) = 0.05D0
		   ESTRATUM(7,IPOIN) = 0.05D0
		   ESTRATUM(8,IPOIN) = 0.05D0
		   ESTRATUM(9,IPOIN) = 0.05D0
		   ESTRATUM(10,IPOIN) = 0.05D0

           ! Zone TM>50 modif couches hautes (BV)
           if(TME(IPOIN).gt.50) then		         
         	  ESTRATUM(1,IPOIN) = 0.1D0
		      ESTRATUM(2,IPOIN) = 0.1D0
		      ESTRATUM(3,IPOIN) = 0.1D0
		      ESTRATUM(4,IPOIN) = 0.1D0		   
!           print *, 'coucou'
           endif
		   
		 ! Zone TM>350 modif couches hautes (BV)  
           if(TME(IPOIN).gt.350) then		         
         	  ESTRATUM(1,IPOIN) = 0.30D0
		      ESTRATUM(2,IPOIN) = 0.30D0
		      ESTRATUM(3,IPOIN) = 0.30D0		    
!           print *, 'coucou'
           endif
		   
		   ! Zone Océan + embouchure (1c substrat)
		   if (Y(IPOIN)-X(IPOIN).ge.6098000.d0.or.
     &		   X(IPOIN).lt.387000) then
		      ESTRATUM(1,IPOIN) = 0.D0
		      ESTRATUM(2,IPOIN) = 0.D0
		      ESTRATUM(3,IPOIN) = 0.D0
		      ESTRATUM(4,IPOIN) = 0.D0
		      ESTRATUM(5,IPOIN) = 0.D0
		      ESTRATUM(6,IPOIN) = 0.D0
		      ESTRATUM(7,IPOIN) = 0.D0
		      ESTRATUM(8,IPOIN) = 0.D0
		      ESTRATUM(9,IPOIN) = 0.D0
		      ESTRATUM(10,IPOIN) = 0.25D0

            ! Zones amont affluents (1c substrat)
		    elseif (x(IPOIN).gt.438000) then
!                	  ESTRATUM(1,IPOIN) = 0.0D0
		      ESTRATUM(1,IPOIN) = 0.0D0
		      ESTRATUM(2,IPOIN) = 0.0D0
		      ESTRATUM(3,IPOIN) = 0.0D0
		      ESTRATUM(4,IPOIN) = 0.0D0
		      ESTRATUM(5,IPOIN) = 0.0D0
		      ESTRATUM(6,IPOIN) = 0.0D0
		      ESTRATUM(7,IPOIN) = 0.0D0
		      ESTRATUM(8,IPOIN) = 0.0D0
		      ESTRATUM(9,IPOIN) = 0.0D0
		      ESTRATUM(10,IPOIN) = 0.5D0
				
           endif
        ENDDO
!
!-----------------------------------------------------------------------
!
      RETURN
      END
